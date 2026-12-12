package com.redditroundup.springrr.services;

import com.google.api.client.http.HttpResponseException;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.RRUser;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.io.IOException;

/**
 * Sends requests to the flask app
 */
@Service
public class FlaskService {
    Logger logger = LoggerFactory.getLogger(FlaskService.class);

    @Autowired
    HttpService httpService;
    @Autowired
    JsonService jsonService;

    @org.springframework.beans.factory.annotation.Value("${flask.base-url}")
    private String flaskBaseUrl;

    public String createUrl(String path) {
        return flaskBaseUrl + path;
    }

    public JSONObject setUserConfig(String body, Long userId) throws IOException {
        return httpService.put(createUrl(String.format("/userConfig/%s", userId.toString())), body);
    }
    public JSONObject copyUserConfig(Long configId, RRUser user) throws IOException, JSONException {
        JSONObject jsonObject = new JSONObject();
        jsonObject.put("config_id", configId);
        jsonObject.put("user_id", user.getId());
        return httpService.put(createUrl("/copyConfig"), jsonObject.toString());
    }

    public JSONObject sendTestRedditMessage(String username) throws IOException, JSONException {
        String url = createUrl(String.format("/testReddit/%s", username));
        try {
            JSONObject resp = httpService.put(url, null);
            return resp;
        } catch (HttpResponseException e) {
            logger.info("exception on /testReddit");
            JSONObject resp = jsonService.jsonStringtoJSONObject(e.getContent());
            return resp;
        }
    }

    public JSONArray getUserConfig(Long userId, String subreddit) throws IOException {
        String url = createUrl(String.format("/userConfig?id=%s", userId.toString()));
        if (subreddit != null && subreddit.length() > 0) {
            url += "&subreddit=" + subreddit;
        }
        return httpService.getArray(url, null);
    }

    public JSONObject deleteUserConfig(String configId, Long userId) throws IOException {
        String url = createUrl(String.format("/userConfig/%s?userId=%s", configId, userId.toString()));
        return httpService.delete(url, null);
    }

    public JSONObject importRedditConfigs(Long userId, String redditName) throws IOException {
        String url = createUrl(String.format("/importReddit?userId=%s&redditName=%s", userId.toString(), redditName));
        return httpService.post(url, null);
    }

    public JSONObject searchSubreddits(String query) throws IOException {
        String url = createUrl(String.format("/search?query=%s", query));
        return httpService.get(url, null);
    }

    public JSONObject deleteAccount(Long id) throws IOException {
        String url = createUrl(String.format("/account?id=%s", id.toString()));
        return httpService.delete(url, null);
    }

    public JSONObject sendPasswordReset(Long userId, DeliveryMethod deliveryMethod, String accountName) throws IOException {
        String url = createUrl(String.format("/forgotPassword?id=%s&deliver=%s&account=%s",
                userId, deliveryMethod.toString(), accountName));
        return httpService.post(url, null);
    }

    public JSONObject checkSubredditValidity(String subreddit) throws IOException {
        String url = createUrl(String.format("/checkSub?sub=%s", subreddit));
        return httpService.get(url, null);
    }

    public JSONObject getPremade(String subreddit, Long userId) throws IOException, JSONException {
        String url = createUrl("/premade/" + subreddit + "/" + userId);
        JSONObject jo = httpService.get(url, null);
        return jo;
    }
}