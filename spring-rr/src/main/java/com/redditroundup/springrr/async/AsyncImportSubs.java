package com.redditroundup.springrr.async;

import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.ConfigRepository;
import com.redditroundup.springrr.model.repository.RedditAccountRepository;
import com.redditroundup.springrr.model.repository.RoundupRepository;
import com.redditroundup.springrr.model.repository.SubredditRepository;
import com.redditroundup.springrr.services.FlaskService;
import com.redditroundup.springrr.services.JsonService;
import com.redditroundup.springrr.services.RedditOauthService;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.BeanUtils;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.messaging.simp.SimpMessagingTemplate;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Component;

import javax.persistence.EntityManager;
import java.io.IOException;
import java.util.*;

import static com.redditroundup.springrr.services.RedditOauthService.SUBREDDIT_IMPORT_LIMIT;

@Component
public class AsyncImportSubs {
    Logger logger = LoggerFactory.getLogger(AsyncImportSubs.class);

    @Autowired
    SubredditRepository subredditRepository;
    @Autowired
    RoundupRepository roundupRepository;
    @Autowired
    ConfigRepository configRepository;

    @Autowired
    RedditAccountRepository redditAccountRepository;

    @Autowired
    JsonService jsonService;

    @Autowired
    FlaskService flaskService;

    @Autowired
    SimpMessagingTemplate websocket;

    @Autowired
    RedditOauthService redditService;

    @Autowired
    private EntityManager entityManager;



    public void sendSubredditListToWebsocket(List<Subreddit> subreddits, RRUser user) throws JSONException {
        String listString = jsonService.objectListToJsonString(subreddits);
        logger.info(String.format("Sending subreddits to websocket for user %s", user.toString()));
        websocket.convertAndSendToUser(user.toString(), "/queue/redditSubscriptions", listString);
    }

    public void sendRedditAccountToWebsocket(RedditAccount redditAccount, RRUser user)
            throws JSONException, InterruptedException {
        redditAccount.setSubscribedTo(null);
        String accountString = jsonService.objectToJsonString(redditAccount);
        logger.info(String.format("Sending reddit account to websocket for user %s", user.toString()));
        websocket.convertAndSendToUser(user.toString(), "/queue/redditSubscriptions", accountString);
    }

    /**
     * Tell the websocket that a new config was created out of band
     * @throws JSONException
     * @throws InterruptedException
     */
    public void sendNewConfigToWebsocket(RRUser user) throws JSONException, InterruptedException {
        JSONObject jsonObject = new JSONObject();
        jsonObject.put("new_configs", true);
        logger.info(String.format("Sending new config alert to websocket for user %s", user.toString()));
        websocket.convertAndSendToUser(user.toString(), "/queue/redditSubscriptions", jsonObject.toString());
    }

    @Async("redditCopy")
    public JSONObject asyncCopyConfig(long roundupId, RRUser user) throws IOException, JSONException, InterruptedException {
        logger.info(String.format("Starting thread to copy config [%s] for user [%s]", roundupId, user.getId()));
        return runCopy(roundupId, user);
    }

    public JSONObject runCopy(long roundupId, RRUser user) throws IOException, JSONException, InterruptedException {
        Optional<Roundup> opt = roundupRepository.findById(roundupId);
        if (opt.isPresent()) {
            Roundup roundup = opt.get();
            Long configId = roundup.getConfig().getId();
            List<Config> byUserAndSubreddit =
                    configRepository.findDistinctByUserAndSubreddit(user, roundup.getConfig().getSubreddit());
            if (byUserAndSubreddit != null && !byUserAndSubreddit.isEmpty()) {
                JSONObject fail = new JSONObject();
                fail.put("error", "exists");
                return fail;
            }
            JSONObject resp = flaskService.copyUserConfig(configId, user);
//            if (resp.has("success")) {
//                Integer newConfigId = (Integer) resp.get("success");
//                entityManager.detach(roundup);
//                roundup.setId(null);
//                Optional<Config> config = configRepository.findById(Long.valueOf(newConfigId));
//                Roundup rCopy = new Roundup();
//                BeanUtils.copyProperties(roundup, rCopy, "id", "roundupPosts");
//
//                config.ifPresent(c -> {
//                    rCopy.setConfig(c);
//                    rCopy.setUsername(user.getDeliveryAccount().getUsername());
//                    roundupRepository.save(rCopy);
//                });
//                sendNewConfigToWebsocket(user);
//            }
            return resp;
        }
        return null;
    }
    @Async("redditImport")
    public void asyncRun(String accessToken, RedditAccount redditAccount, RRUser user){
        logger.info(String.format("Starting thread to import subreddits for reddit user [%s]", redditAccount.getUsername()));
        run(accessToken, redditAccount, user);
    }
    public void run(String accessToken, RedditAccount redditAccount, RRUser user) {
        JSONObject subs;
        String afterParamStr = null;
        Set<String> subNameSet = new HashSet<>();
        List<Subreddit> allSubreddits = new ArrayList<>();
        JSONArray subredditDataList;
        boolean nameAdded = true;
        try {
            do {
                // get the users subreddits
                subs = redditService.getSubredditsUserSubscribedTo(accessToken, afterParamStr, allSubreddits.size());
                JSONObject data = (JSONObject) subs.get("data");
                subredditDataList = (JSONArray) data.get("children");
                ArrayList<Subreddit> nextList = new ArrayList<>();

                // create a SubredditEntity for each item in the list
                for (int i = 0; i < subredditDataList.length(); i++) {
                    JSONObject subObj = subredditDataList.getJSONObject(i);
                    JSONObject d = (JSONObject) subObj.get("data");
                    Subreddit sub = redditService.createSubredditFromJson(d);
                    nameAdded = subNameSet.add(sub.getRedditFullname());
                    sub.setNumSubscribers(sub.getNumSubscribers());
                    if (nameAdded) {
                        allSubreddits.add(sub);
                        nextList.add(sub);
                    } else {
                        break;
                    }
                }
                sendSubredditListToWebsocket(nextList, user);
                try{
                    // look for the next page parameter
                    afterParamStr = data.getString("after");
                } catch(JSONException e2) {
                    afterParamStr = null;
                }
                // SLEEP FOR 1 SECOND SO I DON'T OVERWHELM THE FRONTEND AND CAUSE IT TO FREEZE
                //noinspection BusyWait
                Thread.sleep(1000);
            } while (afterParamStr != null && subredditDataList.length() >= SUBREDDIT_IMPORT_LIMIT && nameAdded);

            // persist this list of subreddits
            allSubreddits = subredditRepository.saveAll(allSubreddits);
            redditAccount.setSubscribedTo(allSubreddits);

            // check if I can send messages to this user
            JSONObject redditTest = flaskService.sendTestRedditMessage(redditAccount.getUsername());
            redditService.handleRedditMessageError(redditTest, redditAccount);

            // persist the reddit account
            redditAccountRepository.saveAndFlush(redditAccount);

            // send reddit account data to the websocket
            sendRedditAccountToWebsocket(redditAccount, user);
        } catch (IOException | JSONException | InterruptedException e) {
            e.printStackTrace();
        }
    }



}