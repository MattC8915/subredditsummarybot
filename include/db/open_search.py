import datetime
import hashlib
import json
import time

from opensearchpy import OpenSearch, ConnectionTimeout, TransportError

from util import Const
from util.Const import REDDIT_SUBMISSION_PREFIX, REDDIT_COMMENT_PREFIX, OS_COMMENTS_INDEX, OS_POSTS_INDEX

client = None
MIGRATE_LIMIT = 10000
MAX_SIZE = 10000
JSON_STATS_INDEX = "json"
JSON_STATS_RESERVED_FIELDS = {"date", "stat_category", "identifier", "stat", "value"}
TRANSIENT_BULK_STATUS_CODES = {429, 502, 503, 504}
MAX_CONDITIONAL_SAVE_TIMEOUT_SECONDS = 20


def logMessage(message):
    try:
        from util.logging import log
        log.logMessage(message)
    except Exception:
        print(message)


def getClient():
    global client
    if not client:
        client = OpenSearch(
            hosts=[{'host': Const.open_search_host, 'port': Const.open_search_port}],
            http_compress=True,  # enables gzip compression for request bodies
            http_auth=Const.open_search_auth,
            use_ssl=True,
            verify_certs=True,
            ssl_assert_hostname=False,
            ssl_show_warn=False,
        )
    return client




def sendPITRequest(method, os_index, body, backoff=15, **kwargs):
    """
    Point in time https://opensearch.org/blog/point-in-time/
    """
    pit = sendRequest(getClient().transport.perform_request, backoff, method="POST",
                      url=f"/{os_index}/_search/point_in_time?keep_alive=5m")
    pit_id = pit.get("pit_id")
    posts = []
    body["pit"] = {"id": pit_id, "keep_alive": "5m"}
    result = sendRequest(method, backoff, body=body, **kwargs)
    new_posts = convertPosts(result, os_index)
    while True:
        posts.extend(new_posts)
        if len(new_posts) < MAX_SIZE:
            break
        time.sleep(3)

        body["search_after"] = result.get("hits").get("hits")[-1]["sort"]
        logMessage(f"Sending PIT request. total results: [{len(posts)}] search_after {body['search_after']}")
        result = sendRequest(method, backoff, body=body, **kwargs)
        new_posts = convertPosts(result, os_index)

    delete_pit = {"pit_id": [pit_id]}
    sendRequest(getClient().transport.perform_request, method="DELETE", url="/_search/point_in_time", body=delete_pit)
    return posts


def sendRequest(function, backoff=5, **kwargs):
    try:
        resp = function(**kwargs)
    except ConnectionTimeout:
        logMessage(f"Opensearch timeout for method {function}. sleeping {backoff} then trying again")
        time.sleep(backoff)
        resp = function(**kwargs)
    return resp


def normalizeJsonStatsCategory(statCategory):
    if hasattr(statCategory, "value"):
        return statCategory.value
    statCategoryStr = str(statCategory)
    if statCategoryStr.startswith("StatCategoryEnum."):
        return statCategoryStr.split(".", 1)[1]
    return statCategoryStr


def formatJsonStatsDate(date):
    if hasattr(date, "isoformat"):
        return date.isoformat()
    return str(date)


def getJsonStatsDocumentId(date, statCategory, identifier):
    dateStr = formatJsonStatsDate(date)
    category = normalizeJsonStatsCategory(statCategory)
    key = json.dumps([dateStr, category, identifier], separators=(",", ":"), default=str)
    return "json_stats_" + hashlib.sha1(key.encode("utf-8")).hexdigest()


def getJsonStatsStatValue(statCategory):
    return normalizeJsonStatsCategory(statCategory)


def formatJsonStatsDocument(date, statCategory, value, identifier):
    data = value if value is not None else {}
    document = {
        "date": formatJsonStatsDate(date),
        "identifier": identifier,
        "stat": getJsonStatsStatValue(statCategory)
    }

    if isinstance(data, dict):
        for key, nextValue in data.items():
            if key == "dedupe":
                if "request_id" not in document and "request_id" not in data:
                    document["request_id"] = nextValue
            elif key not in JSON_STATS_RESERVED_FIELDS:
                document[key] = nextValue
    else:
        document["value"] = data

    return document


def buildJsonStatsBulkBody(stats):
    body = []
    for stat in stats:
        date = stat["date"]
        statCategory = stat["stat_category"]
        value = stat["value"]
        identifier = stat["identifier"]
        documentId = stat.get("document_id") or getJsonStatsDocumentId(date, statCategory, identifier)
        body.append({"index": {"_index": JSON_STATS_INDEX, "_id": documentId}})
        body.append(formatJsonStatsDocument(date, statCategory, value, identifier))
    return body


def getTransientBulkErrors(resp):
    transientErrors = []
    for item in resp.get("items", []):
        indexResult = item.get("index", {})
        if "error" in indexResult and indexResult.get("status") in TRANSIENT_BULK_STATUS_CODES:
            transientErrors.append(indexResult.get("error"))
    return transientErrors


def getPermanentBulkErrors(resp):
    permanentErrors = []
    for item in resp.get("items", []):
        indexResult = item.get("index", {})
        if "error" in indexResult and indexResult.get("status") not in TRANSIENT_BULK_STATUS_CODES:
            permanentErrors.append(indexResult.get("error"))
    return permanentErrors


def checkBulkResponse(resp):
    if not resp or not resp.get("errors"):
        return resp

    itemErrors = []
    for item in resp.get("items", []):
        indexResult = item.get("index", {})
        if "error" in indexResult:
            itemErrors.append(indexResult.get("error"))
    raise RuntimeError(f"OpenSearch bulk request failed: {itemErrors}")


def saveJsonStatsDocuments(stats, backoff=5, maxRetries=2):
    if stats is None or len(stats) == 0:
        return None
    logMessage(f"save json stats to os: {len(stats)}")
    body = buildJsonStatsBulkBody(stats)
    return sendIndexBulk(body, backoff, maxRetries)


def sendIndexBulk(body, backoff=5, maxRetries=2):
    """Bounded retries for unconditional indexing only, never conditional score writes."""
    attempts = 0
    while True:
        try:
            resp = sendRequest(getClient().bulk, backoff, body=body)
        except TransportError as e:
            if e.status_code not in TRANSIENT_BULK_STATUS_CODES or attempts >= maxRetries:
                raise
            attempts += 1
            logMessage(f"Transient OpenSearch transport error. retry {attempts}/{maxRetries}: {e}")
            time.sleep(backoff * attempts)
            continue
        if not isinstance(resp, dict):
            raise RuntimeError("Invalid OpenSearch bulk acknowledgement")
        permanentErrors = getPermanentBulkErrors(resp) if resp and resp.get("errors") else []
        if len(permanentErrors) > 0:
            break
        transientErrors = getTransientBulkErrors(resp) if resp and resp.get("errors") else []
        if len(transientErrors) == 0 or attempts >= maxRetries:
            break
        attempts += 1
        logMessage(f"Transient OpenSearch bulk errors. retry {attempts}/{maxRetries}: {transientErrors}")
        time.sleep(backoff * attempts)
    return checkBulkResponse(resp)


def saveJsonStatsDocument(date, statCategory, value, identifier, backoff=5):
    stat = {
        "date": date,
        "stat_category": statCategory,
        "value": value,
        "identifier": identifier
    }
    return saveJsonStatsDocuments([stat], backoff)


def getJsonStatsDocumentCount(backoff=5):
    resp = sendRequest(getClient().count, backoff, index=JSON_STATS_INDEX)
    return resp.get("count", 0)

def savePosts(post_list, index, backoff=5):
    if post_list is None or len(post_list) == 0:
        return
    logMessage(f"save to os: {len(post_list)} {index}")
    body = []
    for p in post_list:
        meta = {"index": {"_index": index, "_id": p.id}}
        data = p.to_json()
        body.append(meta)
        body.append(data)
    response = sendIndexBulk(body, backoff)
    items = response.get("items") if isinstance(response, dict) else None
    if not isinstance(items, list) or len(items) != len(post_list):
        raise RuntimeError("OpenSearch bulk acknowledgement missing items")
    for post, item in zip(post_list, items):
        result = item.get("index", {}) if isinstance(item, dict) else {}
        if not isinstance(result, dict) or result.get("_id") != post.id or result.get("status") not in (200, 201) or "error" in result:
            raise RuntimeError("OpenSearch bulk item not acknowledged")
    checkBulkResponse(response)
    return response


def savePostsConditionally(postList, index, baselines, requestTimeout=20):
    """Persist prepared Reddit objects once using OpenSearch optimistic concurrency.

    ``baselines`` maps each Reddit ID to the ``_seq_no``/``_primary_term``
    observed after the claim was acquired. A ``None`` baseline means the
    document was missing and must be created, not overwritten. This method
    intentionally does not retry: a transport failure leaves the write outcome
    unknown and the caller must real-time reload before deciding what is safe.
    """
    if not postList:
        return []
    if len(postList) > 100:
        raise ValueError("Conditional score persistence is limited to 100 documents")
    if requestTimeout <= 0:
        raise ValueError("Conditional score persistence requires a positive request timeout")
    requestTimeout = min(requestTimeout, MAX_CONDITIONAL_SAVE_TIMEOUT_SECONDS)

    body = []
    operations = []
    seenIds = set()
    for post in postList:
        redditId = post.id
        if redditId in seenIds:
            raise ValueError(f"Duplicate Reddit ID in conditional persistence batch: {redditId}")
        seenIds.add(redditId)
        if redditId not in baselines:
            raise ValueError(f"Missing OpenSearch baseline for Reddit ID: {redditId}")

        baseline = baselines[redditId]
        if baseline is None:
            operation = "create"
            metadata = {"_index": index, "_id": redditId}
        else:
            if baseline.get("_seq_no") is None or baseline.get("_primary_term") is None:
                raise ValueError(f"Incomplete OpenSearch baseline for Reddit ID: {redditId}")
            operation = "index"
            metadata = {
                "_index": index,
                "_id": redditId,
                "if_seq_no": baseline["_seq_no"],
                "if_primary_term": baseline["_primary_term"],
            }
        operations.append(operation)
        body.append({operation: metadata})
        body.append(post.to_json())

    logMessage(f"conditionally save to os: {len(postList)} {index}")
    try:
        response = getClient().bulk(
            body=body,
            refresh=False,
            request_timeout=requestTimeout,
        )
    except Exception as error:
        return [{
            "id": post.id,
            "outcome": "uncertain",
            "error": type(error).__name__,
        } for post in postList]

    items = response.get("items") if isinstance(response, dict) else None
    if not isinstance(items, list) or len(items) != len(postList):
        return [{
            "id": post.id,
            "outcome": "uncertain",
            "error": "malformedResponse",
        } for post in postList]

    results = []
    for post, operation, item in zip(postList, operations, items):
        operationResult = item.get(operation) if isinstance(item, dict) else None
        if not isinstance(operationResult, dict):
            return [{
                "id": candidate.id,
                "outcome": "uncertain",
                "error": "malformedResponse",
            } for candidate in postList]
        returnedId = operationResult.get("_id")
        if returnedId is not None and returnedId != post.id:
            return [{
                "id": candidate.id,
                "outcome": "uncertain",
                "error": "malformedResponse",
            } for candidate in postList]
        status = operationResult.get("status")
        if not isinstance(status, int):
            return [{
                "id": candidate.id,
                "outcome": "uncertain",
                "error": "malformedResponse",
            } for candidate in postList]
        if 200 <= status < 300:
            result = {"id": post.id, "outcome": "persisted", "status": status}
        elif status == 409:
            result = {"id": post.id, "outcome": "versionConflict", "status": status}
        else:
            result = {"id": post.id, "outcome": "failed", "status": status}
            if "error" in operationResult:
                result["error"] = operationResult["error"]
        results.append(result)
    return results


def test_migrate_post(post_id):

    from roundup.gather_posts import redditInfoEndpoint
    result = redditInfoEndpoint([Const.REDDIT_SUBMISSION_PREFIX + post_id])
    savePosts(result, Const.OS_POSTS_INDEX)


def convertPostSource(source, index):
    from model import reddit_entities as red
    return red.Post.from_json(source) if index == OS_POSTS_INDEX else red.Comment.from_json(source)


def convertPosts(result, index):
    p = [convertPostSource(a["_source"], index) for a in result['hits']['hits']]
    logMessage(f"Converted {len(p)} posts from OS")
    return p


def attachParents(sub_posts, parent_map):
    for post in sub_posts:
        try:
            comments = parent_map.pop(post.id)
        except KeyError:
            comments = []
        for comment in comments:
            comment.parent_flair = post.link_flair_text
            comment.parent_title = post.title
            comment.parent_score = post.score
            comment.parent_url = post.url
            comment.parent_post = post


def attachParentPostsForComments(sub_comments: list, sub_posts=None, backoff=5,
                                 allowRedditFallback=True):
    """
    Attaches the parent post to each comment object. If the parent is not in the db we get its data from reddit
    :param sub_comments:
    :param sub_posts:
    :return:
    """
    if not sub_posts:
        sub_posts = []

    parent_map = {}
    for c in sub_comments:
        if c.parent_title is not None:
            continue
        pid = c.parent_post_id.replace(REDDIT_SUBMISSION_PREFIX, "")
        if pid in parent_map:
            parent_map.get(pid).append(c)
        else:
            parent_map[pid] = [c]

    logMessage("Attaching parents")
    attachParents(sub_posts, parent_map)

    if len(parent_map.keys()) > 0:
        os_parents = getOsPostsById(list(parent_map.keys()), OS_POSTS_INDEX, backoff)
        logMessage(f"Found parent posts from OS. {len(os_parents)} posts")
        attachParents(os_parents, parent_map)

    if allowRedditFallback and len(parent_map.keys()) > 0:
        from roundup.gather_posts import redditInfoEndpoint
        r_parents = redditInfoEndpoint(list(parent_map.keys()), False, 1000)
        logMessage(f"Found parent posts from REDDIT. {len(r_parents)} posts")
        attachParents(r_parents, parent_map)




def convertIds(ids):
    if len(ids) == 0:
        return []

    first = ids[0]
    if first.startswith(REDDIT_SUBMISSION_PREFIX):
        ids = [i.replace(REDDIT_SUBMISSION_PREFIX, "") for i in ids]

    if first.startswith(REDDIT_COMMENT_PREFIX):
        ids = [i.replace(REDDIT_COMMENT_PREFIX, "") for i in ids]
    return ids


def getOsPostsById(ids, os_index, backoff=5):
    if len(ids) == 0:
        return []
    ids = convertIds(ids)

    body = {
        "size": len(ids),
        "query": {
            "ids": {
                "values": [
                    i for i in ids
                ]
            }
        }
    }
    result = sendRequest(getClient().search, 5, body=body, index=os_index)
    return convertPosts(result, os_index)


def getOsPostsByIdRealtime(ids, osIndex, requestTimeout=None):
    """Return exact documents and OCC metadata from a real-time multi-get."""
    if not ids:
        return {"documents": {}, "missingIds": []}
    normalizedIds = convertIds(list(ids))
    if len(set(normalizedIds)) != len(normalizedIds):
        raise ValueError("Real-time OpenSearch lookup requires unique Reddit IDs")

    kwargs = {
        "index": osIndex,
        "body": {"ids": normalizedIds},
        "realtime": True,
    }
    if requestTimeout is not None:
        kwargs["request_timeout"] = requestTimeout
    response = getClient().mget(**kwargs)
    docs = response.get("docs") if isinstance(response, dict) else None
    if not isinstance(docs, list) or len(docs) != len(normalizedIds):
        raise RuntimeError("OpenSearch real-time mget returned a malformed response")

    documents = {}
    missingIds = []
    for expectedId, doc in zip(normalizedIds, docs):
        if not isinstance(doc, dict) or doc.get("_id") != expectedId:
            raise RuntimeError("OpenSearch real-time mget returned an unexpected Reddit ID")
        if not doc.get("found"):
            missingIds.append(expectedId)
            continue
        if (not isinstance(doc.get("_source"), dict)
                or doc.get("_seq_no") is None
                or doc.get("_primary_term") is None):
            raise RuntimeError(
                f"OpenSearch document lacked optimistic-concurrency metadata: {expectedId}"
            )
        documents[expectedId] = {
            "object": convertPostSource(doc["_source"], osIndex),
            "_seq_no": doc["_seq_no"],
            "_primary_term": doc["_primary_term"],
        }
    logMessage(f"Real-time loaded {len(documents)} {osIndex} documents; missing {len(missingIds)}")
    return {"documents": documents, "missingIds": missingIds}


def getOsPostsByDay(subreddit, days, os_index):
    first_day = format_date(days[0]) + "T00:00:00"
    last_day = format_date(days[-1] + datetime.timedelta(days=1))
    if len(days) > 1 and first_day > last_day:
        raise Exception(f"first day > last day. {first_day} > {last_day}")
    body = {
        "size": MAX_SIZE,
        "query": {
            "bool": {
                "filter": [
                    {
                        "term": {
                            "subreddit": subreddit.lower()
                        }
                    },
                    {
                        "range": {
                            "created_date": {
                                "gte": first_day,
                                "lte": last_day
                            }
                        }
                    }
                ]
            }
        },
        "sort": [
            {
                "created_utc": {
                    "order": "asc"
                }
            }
        ]
    }
    return sendPITRequest(getClient().search, os_index, body)


def getNumberPostsForSubs(num_days=15, max_subs=5000, subs=None):
    d = datetime.date.today() - datetime.timedelta(days=num_days)
    filters = [{
        "range": {
            "created_date": {
                "gte": format_date(d)
            }
        }
    }]
    if subs:
        filters.append({
            "terms": {
                "subreddit": subs
            }
        })
    query = {
        "size": 0,
        "query": {
            "bool": {
                "filter": filters
            }
        },
        "aggs": {
            "facet_sub": {
                "terms": {
                    "field": "subreddit",
                    "size": max_subs
                }
            }
        }
    }
    post_result = sendRequest(getClient().search, body=query, index=OS_POSTS_INDEX)
    comment_result = sendRequest(getClient().search, body=query, index=OS_COMMENTS_INDEX)
    posts_map = {r["key"]: r["doc_count"] for r in post_result["aggregations"]["facet_sub"]["buckets"]}
    for r in comment_result["aggregations"]["facet_sub"]["buckets"]:
        sub = r["key"]
        count = r["doc_count"]
        if sub in posts_map:
            posts_map[sub] += count
        else:
            posts_map[sub] = count
    return posts_map


def getPostsSinceTimeStamp(subreddit, timestamp, os_index):
    filters = [{
        "range": {
            "created_utc": {
                "gte": timestamp
            }
        }
    }]

    if subreddit:
        filters.append({
            "term": {
                "subreddit": subreddit.lower()
            }
        })

    body = {
        "size": MAX_SIZE,
        "query": {
            "bool": {
                "filter": filters
            }
        },
        "sort": [
            {
                "created_utc": {
                    "order": "asc"
                }
            }
        ]
    }
    return sendPITRequest(getClient().search, os_index, body)


def getMostRecentPostForSub(sub, os_index):
    body = {
        "query": {
            "bool": {
                "filter": {
                    "term": {
                        "subreddit": sub.lower()
                    }
                }
            }
        },
        "size": 1,
        "sort": [
            {
                "created_utc": {
                    "order": "desc"
                }
            }
        ]
    }
    result = sendRequest(getClient().search, 5, body=body, index=os_index)
    posts = convertPosts(result, os_index)
    if len(posts) == 0:
        return None
    return posts[0]


def getPostsById(ids, os_index):
    body = {
        "query": {
            "ids": {
                "values": ids
            }
        },
        "size": MAX_SIZE,
        "sort": [
            {
                "created_utc": {
                    "order": "asc"
                }
            }
        ]
    }
    return sendPITRequest(getClient().search, os_index, body)


def format_date(d):
    return d.strftime("%Y-%m-%d")
