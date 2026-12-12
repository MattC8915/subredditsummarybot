package com.redditroundup.springrr.services;

import com.github.scribejava.core.builder.ServiceBuilder;
import com.github.scribejava.core.oauth.OAuth20Service;
import com.redditroundup.springrr.model.entity.RedditAccount;
import com.redditroundup.springrr.model.entity.Subreddit;
import com.redditroundup.springrr.model.repository.RedditAccountRepository;
import com.redditroundup.springrr.model.repository.SubredditRepository;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.PropertySource;
import org.springframework.stereotype.Component;
import org.springframework.stereotype.Service;
import org.springframework.util.StringUtils;

import java.io.IOException;

import static com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;

@Service
@Component
//@PropertySource(value = "classpath:/application.yml")
public class RedditOauthService { //extends MyOauth2ApiService{
    Logger logger = LoggerFactory.getLogger(RedditOauthService.class);

    @Autowired
    SubredditRepository subredditRepository;

    @Autowired
    RedditAccountRepository redditAccountRepository;

    @Autowired
    HttpService httpService;

    public static final int SUBREDDIT_IMPORT_LIMIT = 50;

    public static final String OAUTH_API_DOMAIN = "https://oauth.reddit.com";

    /** Documentation https://www.reddit.com/dev/api/#GET_subreddits_mine_subscriber */
    public static final String USER_ID_ENDPOINT = OAUTH_API_DOMAIN + "/api/v1/me";
    public static final String USER_SUBS_ENDPOINT = OAUTH_API_DOMAIN + "/subreddits/mine/subscriber";
    public static final String SEARCH_SUBS_ENDPOINT = OAUTH_API_DOMAIN + "/subreddits/search/?limit=100&sort=relevance";
    public String SCOPE = "identity,mysubreddits";
    public String CALLBACK_PATH = "/redditCallback";

    @Value(value = "${reddit.client.id}")
    public String CLIENT_ID;

    @Value(value = "${reddit.client.secret}")
    public String CLIENT_SECRET;

    OAuth20Service redditService = null;

    public String getUserSubscribedToEndpoint(int limit) {
        String endpoint = USER_SUBS_ENDPOINT;
        endpoint += "?limit=" + limit;
        return endpoint;
    }

    @Autowired
    public RedditOauthService(SubredditRepository subredditRepository, RedditAccountRepository redditAccountRepository,
                              HttpService httpService) {
        this.subredditRepository = subredditRepository;
        this.redditAccountRepository = redditAccountRepository;
        this.httpService = httpService;
    }

    public OAuth20Service getService() {
        if (redditService == null) {
            logger.info("Creating reddit service. Base url: {}", R4R_BASE_URL);
            logger.info("Creating reddit service. Callback: {}", CALLBACK_PATH);
                this.redditService = new ServiceBuilder(CLIENT_ID)
                    .apiSecret(CLIENT_SECRET)
                    .callback(String.format("%s%s", R4R_BASE_URL, CALLBACK_PATH))
                    .defaultScope(SCOPE)
                    .userAgent(System.getenv().getOrDefault("REDDIT_USER_AGENT", "subredditsummarybot-web/1.0"))
                    .build(RedditApi.instance());
        }
        return redditService;
    }

    public JSONObject getUserInfo(final String token ) throws IOException {
        return httpService.get(USER_ID_ENDPOINT, token);
    }

    public JSONObject getSubredditsUserSubscribedTo(final String token, String afterParam, int count)
            throws IOException {
        String url = getUserSubscribedToEndpoint(SUBREDDIT_IMPORT_LIMIT);
        if (afterParam != null) {
            url += "&after=" + afterParam;
        }
        if (count > 0) {
            // this is the OFFSET
            url += "&count=" + count;
        }
        return httpService.get(url, token);
    }

    public void handleRedditMessageError(JSONObject redditResp, RedditAccount redditAccount) throws JSONException {
        String errorMsg = null;
        if (redditResp.has("error")) {
            errorMsg = redditResp.getString("error");
        }
        redditAccount.setMessageError(errorMsg);
    }

    public Subreddit createSubredditFromJson(JSONObject jsonSub) throws JSONException {
        String display = jsonSub.getString("display_name");
        String description = jsonSub.getString("public_description");
        String title = jsonSub.getString("title");
        if (description.length() > 10000) {
            description = description.substring(0, 9999);
        }
        String fullname = display;
        try {
            fullname = jsonSub.getString("name");
        } catch(JSONException e) {
            // ignore
        }
        Boolean over18 = jsonSub.getBoolean("over18");
        int subscribers = jsonSub.getInt("subscribers");

        Subreddit sub = subredditRepository.findByNameIgnoreCase(display);
        if (sub == null) {
            sub = new Subreddit(display, subscribers, fullname, over18, description, title, true);
        } else {
            sub.setNew(false);
        }
        return sub;
    }

}