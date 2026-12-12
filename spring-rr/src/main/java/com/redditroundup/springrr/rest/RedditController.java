package com.redditroundup.springrr.rest;

import com.github.scribejava.core.model.OAuth2AccessToken;
import com.redditroundup.springrr.async.AsyncImportSubs;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import com.redditroundup.springrr.services.FlaskService;
import com.redditroundup.springrr.services.JsonService;
import com.redditroundup.springrr.services.RedditOauthService;
import com.redditroundup.springrr.services.UserConfigService;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.cache.CacheManager;
import org.springframework.http.ResponseEntity;
import org.springframework.messaging.simp.SimpMessagingTemplate;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;

import javax.websocket.server.PathParam;
import java.io.IOException;
import java.util.*;
import java.util.concurrent.ExecutionException;
import java.util.stream.Collectors;

import static com.redditroundup.springrr.model.entity.OauthToken.SourceWebsite.REDDIT;
import static com.redditroundup.springrr.model.entity.OauthToken.TokenType.STATE;


/**
 * Contains methods for authentication with reddit
 */
@RestController
public class RedditController extends NavController{
    Logger logger = LoggerFactory.getLogger(RedditController.class);

    RedditOauthService redditService;
    FlaskService flaskService;
    SubredditRepository subredditRepository;
    UserConfigService userConfigService;
    RedditAccountRepository redditAccountRepository;
    OauthTokenRepository oauthTokenRepository;
    CacheManager cacheManager;
    final AsyncImportSubs asyncImportSubs;

    final SimpMessagingTemplate websocket;

    public RedditController(RedditOauthService redditService, FlaskService flaskService, JsonService jsonService,
                            SubredditRepository subredditRepository, AsyncImportSubs asyncImportSubs,
                            UserConfigService userConfigService, RedditAccountRepository redditAccountRepository,
                            OauthTokenRepository oauthTokenRepository, RRUserRepository rrUserRepository, SimpMessagingTemplate websocket,
                            CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
        this.redditService = redditService;
        this.flaskService = flaskService;
        this.subredditRepository = subredditRepository;
        this.userConfigService = userConfigService;
        this.redditAccountRepository = redditAccountRepository;
        this.oauthTokenRepository = oauthTokenRepository;
        this.asyncImportSubs = asyncImportSubs;
        this.websocket = websocket;
    }


    @PutMapping("/state/{stateVal}")
    public ResponseEntity<String> saveRedditOauthState(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                                       @PathVariable String stateVal) {
        RRUser user = getUserFromPrincipal(principal);
        try {
            OauthToken existingState = oauthTokenRepository.findByUserAndWebsiteAndTokenType(user, REDDIT, STATE);
            if (existingState != null) {
                oauthTokenRepository.delete(existingState);
            }
            OauthToken oauthState = new OauthToken(user, stateVal, REDDIT, STATE, null);
            oauthTokenRepository.saveAndFlush(oauthState);
            return successJsonResponse();
        } catch (Exception e) {
            OauthToken state = oauthTokenRepository.findByUserAndWebsiteAndTokenType(user, REDDIT, STATE);
            oauthTokenRepository.delete(state);
            return errorJsonResponse();
        }
    }

    @PutMapping("/redditTest")
    @ResponseBody
    public ResponseEntity<String> testSendingRedditMessage(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal)
            throws IOException, JSONException {
        RRUser user = getUserFromPrincipal(principal);
        RedditAccount redditAccount = user.getRedditAccount();

        // check if I can send messages to this reddit account
        JSONObject redditTest = flaskService.sendTestRedditMessage(redditAccount.getUsername());
        redditService.handleRedditMessageError(redditTest, redditAccount);

        // persist
        redditAccountRepository.saveAndFlush(redditAccount);

        // the front end should already have the subreddit list, don't send it again
        redditAccount.setSubscribedTo(null);

        // return response
        String responseStr = jsonService.objectToJsonString(redditAccount);
        return successJsonResponse(responseStr);
    }

    /**
     * This is the callback url after authorizing a reddit account
     */
    @Transactional
    @GetMapping("/redditCallback")
    public ModelAndView redditCallback(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                       @PathParam("code") String code,
                                       @PathParam("state") String state,
                                       RedirectAttributes attributes) {
        RRUser user = getUserFromPrincipal(principal);
        OauthToken oauthState = state == null ? null : oauthTokenRepository.findByUserAndToken(user, state);
        attributes.addAttribute("websocket", "true");
        if (oauthState != null) {
            // this is a one-time code. So delete it now
            oauthTokenRepository.delete(oauthState);
        }

        if (code == null || oauthState == null) {
            logger.error("Oauth code or state were null");
            attributes.addAttribute("toast", "redditfailure");
            return navToCorrectLocation(principal, attributes, null, true);
        }
        String redditUsername;
        try {
            logger.info(String.format("Getting reddit access token for user [%s]", user.getId()));
            OAuth2AccessToken accessToken = redditService.getService().getAccessToken(code);
            JSONObject redditJsonResp = redditService.getUserInfo(accessToken.getAccessToken());
            redditUsername = (String) redditJsonResp.get("name");

            // delete existing account and create new one
            RedditAccount newDeliveryAccount = (RedditAccount) userConfigService.changeDeliveryAccount(
                    user, redditUsername, DeliveryMethod.REDDIT);

            if (newDeliveryAccount == null) {
                attributes.addAttribute("toast", "redditAlreadyUsed");
                // this account is in use by another user
                return navToCorrectLocation(principal, attributes, "/profile", false);
            }

            user.setRedditAccount(newDeliveryAccount);
            newDeliveryAccount.setVerified(true);
            // save
            newDeliveryAccount = redditAccountRepository.saveAndFlush(newDeliveryAccount);
            // update configs and categories to use the new name

            // start a thread to import the user's subscribed subreddits
            asyncImportSubs.asyncRun(accessToken.getAccessToken(), newDeliveryAccount, user);
            attributes.addAttribute("toast", "redditsuccess");
        } catch (IOException | InterruptedException | ExecutionException | JSONException e) {
            logger.error(String.format("Error getting access token for user [%d]", user.getId()), e);
            attributes.addAttribute("toast", "redditfailure");
            return navToCorrectLocation(principal, attributes, "/profile", false);
        }
        // import the reddit users existing subredditsummarybot configs
        try {
            flaskService.importRedditConfigs(user.getId(), redditUsername);
        } catch (IOException e) {
            e.printStackTrace();
        }
        return navToCorrectLocation(principal, attributes, null, false);
    }


    @GetMapping("/api/search")
    @ResponseBody
    public String searchSubreddits(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                   @PathParam("query") String query) throws IOException {
        query = query.strip();
        List<Subreddit> entityList = subredditRepository.findAllByNameContainingIgnoreCase(query);
        Set<String> uniqueFullnames = new HashSet<>();
        if (entityList.size() < 10) {
            JSONObject resp = flaskService.searchSubreddits(query);
            List<Subreddit> newEntities = new ArrayList<>();
            try {
                JSONArray subs = resp.getJSONArray("success");
                for (int i = 0; i < subs.length(); i++) {
                    try {
                        JSONObject nextSub = subs.getJSONObject(i);
                        Subreddit sub = redditService.createSubredditFromJson(nextSub);
                        if (sub != null) {
                            entityList.add(sub);
                            if (sub.isNew() && !uniqueFullnames.contains(sub.getRedditFullname())) {
                                newEntities.add(sub);
                            }
                            uniqueFullnames.add(sub.getRedditFullname());
                        }
                    } catch (JSONException e) {
                        e.printStackTrace();
                    }
                }
                subredditRepository.saveAll(newEntities);
            } catch (JSONException e) {
                return "{[]}";
            }
        }
        List<Subreddit> result = new ArrayList<>(new HashSet<>(entityList))
                .stream()
                .sorted(Comparator.comparing(Subreddit::getOver18))
                .collect(Collectors.toList());
        String str = jsonService.objectListToJsonString(result);
        return str;
    }

    @GetMapping("/api/checkSub/{sub}")
    @ResponseBody
    public String checkSubredditValidity(@PathVariable("sub") String subreddit) throws IOException {
        logger.info(String.format("Checking if subreddit exists: [%s]", subreddit));
        JSONObject resp = flaskService.checkSubredditValidity(subreddit);
        return resp.toString();
    }
}
