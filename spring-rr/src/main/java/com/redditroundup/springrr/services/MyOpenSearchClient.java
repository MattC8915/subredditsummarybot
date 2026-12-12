package com.redditroundup.springrr.services;

import com.redditroundup.springrr.model.entity.OsRedditComment;
import com.redditroundup.springrr.model.entity.OsRedditPost;
import com.redditroundup.springrr.model.entity.OsRedditSuper;
import com.redditroundup.springrr.model.entity.RoundupPost;
import com.redditroundup.springrr.model.repository.BareBonesRoundupPost;
import org.apache.hc.client5.http.auth.AuthScope;
import org.apache.hc.client5.http.auth.UsernamePasswordCredentials;
import org.apache.hc.client5.http.impl.auth.BasicCredentialsProvider;
import org.apache.hc.client5.http.impl.nio.PoolingAsyncClientConnectionManager;
import org.apache.hc.client5.http.impl.nio.PoolingAsyncClientConnectionManagerBuilder;
import org.apache.hc.client5.http.ssl.ClientTlsStrategyBuilder;
import org.apache.hc.core5.function.Factory;
import org.apache.hc.core5.http.HttpHost;
import org.apache.hc.core5.http.nio.ssl.TlsStrategy;
import org.apache.hc.core5.reactor.ssl.TlsDetails;
import org.apache.hc.core5.ssl.SSLContextBuilder;
import org.opensearch.client.opensearch.OpenSearchClient;
import org.opensearch.client.opensearch._types.query_dsl.IdsQuery;
import org.opensearch.client.opensearch._types.query_dsl.Query;
import org.opensearch.client.opensearch.core.MsearchRequest;
import org.opensearch.client.opensearch.core.MsearchResponse;
import org.opensearch.client.opensearch.core.SearchRequest;
import org.opensearch.client.opensearch.core.SearchResponse;
import org.opensearch.client.opensearch.core.msearch.MultiSearchResponseItem;
import org.opensearch.client.opensearch.core.msearch.MultisearchBody;
import org.opensearch.client.opensearch.core.msearch.MultisearchHeader;
import org.opensearch.client.opensearch.core.msearch.RequestItem;
import org.opensearch.client.opensearch.core.search.Hit;
import org.opensearch.client.transport.OpenSearchTransport;
import org.opensearch.client.transport.httpclient5.ApacheHttpClient5TransportBuilder;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;

import java.io.IOException;
import java.util.*;
import java.util.function.Function;
import java.util.stream.Collectors;

import static com.redditroundup.springrr.enums.Constants.*;

@Service
public class MyOpenSearchClient {
    
    private static final Logger log = LoggerFactory.getLogger(MyOpenSearchClient.class);
    public OpenSearchClient client;

    public OpenSearchClient getClient() throws Exception {
        if (client == null) {
            client = createClient();
        }
        return client;
    }

     public OpenSearchClient createClient() throws Exception {
        final HttpHost host = new HttpHost(System.getenv().getOrDefault("OS_SCHEME", "https"), OS_HOST, OS_PORT);
        final BasicCredentialsProvider credentialsProvider = new BasicCredentialsProvider();
        credentialsProvider.setCredentials(new AuthScope(host), new UsernamePasswordCredentials(OS_USER, OS_PASSWORD.toCharArray()));

        final SSLContext sslcontext = SSLContextBuilder
                .create()
                .build();

        final ApacheHttpClient5TransportBuilder builder = ApacheHttpClient5TransportBuilder.builder(host);
        builder.setHttpClientConfigCallback(httpClientBuilder -> {
            final TlsStrategy tlsStrategy = ClientTlsStrategyBuilder.create()
                    .setSslContext(sslcontext)
                    // See https://issues.apache.org/jira/browse/HTTPCLIENT-2219
                    .setTlsDetailsFactory(new Factory<SSLEngine, TlsDetails>() {
                        @Override
                        public TlsDetails create(final SSLEngine sslEngine) {
                            return new TlsDetails(sslEngine.getSession(), sslEngine.getApplicationProtocol());
                        }
                    })
                    .build();

            final PoolingAsyncClientConnectionManager connectionManager = PoolingAsyncClientConnectionManagerBuilder
                    .create()
                    .setTlsStrategy(tlsStrategy)
                    .build();

            return httpClientBuilder
                    .setDefaultCredentialsProvider(credentialsProvider)
                    .setConnectionManager(connectionManager);
        });

        final OpenSearchTransport transport = builder.build();
         return new OpenSearchClient(transport);
    }

    public void attachRedditObjects(List<BareBonesRoundupPost> roundupMatchingPosts) throws Exception {

        Map<String, BareBonesRoundupPost> postIdMap = roundupMatchingPosts.stream()
                .filter(f -> f.getPostId() != null)
                .collect(Collectors.toMap(BareBonesRoundupPost::getPostId, Function.identity()));
        Map<String, BareBonesRoundupPost> commentIdMap = roundupMatchingPosts.stream()
                .filter(f -> f.getCommentId() != null)
                .collect(Collectors.toMap(BareBonesRoundupPost::getCommentId, Function.identity()));


        List<String> postIds = new ArrayList<>(postIdMap.keySet());
        List<String> commentIds = new ArrayList<>(commentIdMap.keySet());
//        Map<String, BareBonesRoundupPost> parentIdMap = commentIdMap.values()
//                .stream()
//                .collect(Collectors.toMap(p -> p.getComment().getParent_post_id(), Function.identity()));
//        postIds.addAll(parentIdMap.keySet());

        Query query = null;
        String index = null;
        List<Hit<OsRedditSuper>> hits;
        if (postIds.isEmpty() && commentIds.isEmpty()) {
            return;
        } else if (!postIds.isEmpty() && !commentIds.isEmpty()) {
             hits = multiSearch(postIds, commentIds);
        } else {
            if (!postIds.isEmpty()) {
                index = OS_POSTS_INDEX;
                query = new Query.Builder()
                        .ids(new IdsQuery.Builder()
                                .values(postIds)
                                .build())
                        .build();
            } else {
                index = OS_COMMENTS_INDEX;
                query = new Query.Builder()
                        .ids(new IdsQuery.Builder()
                                .values(commentIds)
                                .build())
                        .build();
            }
            SearchRequest searchRequest = new SearchRequest.Builder().index(index)
                    .query(query)
                    .size(postIds.size() > 0 ? postIds.size() : commentIds.size())
                    .build();
            SearchResponse<OsRedditSuper> response = getClient().search(searchRequest, OsRedditSuper.class);
            log.info("Found {} posts out of {}. In {} ms", response.hits().hits().size(), postIds.size(), response.took());
            hits = response.hits().hits();
        }
        long start = Calendar.getInstance().getTimeInMillis();

        // populate comments
        for (Hit<? extends OsRedditSuper> hit : hits) {
            OsRedditSuper nextRedditEntity = hit.source();
            if (nextRedditEntity instanceof OsRedditComment) {
                BareBonesRoundupPost rp = commentIdMap.get(nextRedditEntity.getId());
                rp.setComment((OsRedditComment) nextRedditEntity);
            }
        }
        // populate posts & parent posts
        for (Hit<? extends OsRedditSuper> hit : hits) {
            OsRedditSuper nextRedditEntity = hit.source();
            if (nextRedditEntity instanceof OsRedditPost) {
                BareBonesRoundupPost rp = postIdMap.get(nextRedditEntity.getId());
                rp.setPost((OsRedditPost) nextRedditEntity);
//                if (parentIdMap.containsKey(nextRedditEntity.getId())) {
//                    BareBonesRoundupPost child = parentIdMap.get(nextRedditEntity.getId());
//                    child.setParentPost((OsRedditPost) nextRedditEntity);
//                }
            }
        }
        long end = Calendar.getInstance().getTimeInMillis();
        log.info("Associating took {} ms", end - start);
        return;
    }

    private ArrayList<Hit<OsRedditSuper>> multiSearch(List<String> postIds, List<String> commentIds) throws IOException {

        Query postQuery = new Query.Builder()
                .ids(new IdsQuery.Builder()
                        .values(postIds)
                        .build())
                .build();
        Query commentQuery = new Query.Builder()
                .ids(new IdsQuery.Builder()
                        .values(commentIds)
                        .build())
                .build();

        RequestItem commentReq = new RequestItem.Builder()
                .body(new MultisearchBody.Builder()
                        .query(commentQuery)
                        .size(commentIds.size())
                        .build())
                .header(new MultisearchHeader.Builder()
                        .index(OS_COMMENTS_INDEX)
                        .build())
                .build();
        RequestItem postReq = new RequestItem.Builder()
                .body(new MultisearchBody.Builder()
                        .query(postQuery)
                        .size(postIds.size())
                        .build())
                .header(new MultisearchHeader.Builder()
                        .index(OS_POSTS_INDEX)
                        .build())
                .build();
        MsearchRequest request = new MsearchRequest.Builder()
                .index(OS_POSTS_INDEX + "," + OS_COMMENTS_INDEX)
                .searches(commentReq, postReq)
                .build();
        MsearchResponse<OsRedditSuper> msearch = client.msearch(request, OsRedditSuper.class);
        ArrayList<Hit<OsRedditSuper>> objects = new ArrayList<>();
        for (MultiSearchResponseItem<OsRedditSuper> responseItem : msearch.responses()) {
            objects.addAll(responseItem.result().hits().hits());
        }
        log.info("Found {} posts out of {}. In {} ms", objects.size(), postIds.size() + commentIds.size(), msearch.took());

        return objects;
    }
}