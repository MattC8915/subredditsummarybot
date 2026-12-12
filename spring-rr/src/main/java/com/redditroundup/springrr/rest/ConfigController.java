package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.async.AsyncImportSubs;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import com.redditroundup.springrr.services.EmailService;
import com.redditroundup.springrr.services.FlaskService;
import com.redditroundup.springrr.services.JsonService;
import com.redditroundup.springrr.services.SpotifyOauthService;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.cache.CacheManager;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import javax.websocket.server.PathParam;
import java.io.IOException;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Optional;

@RestController
public class ConfigController extends ControllerHelper{
    @org.springframework.beans.factory.annotation.Value("${mail.feedback-to:}")
    private String feedbackTo;

    Logger logger = LoggerFactory.getLogger(ConfigController.class);

    @Autowired
    FlaskService flaskService;

    @Autowired
    SpotifyOauthService spotifyOauthService;

    @Autowired
    UserFeedbackRepository userFeedbackRepository;

    @Autowired
    OauthTokenRepository oauthTokenRepository;

    @Autowired
    AsyncImportSubs asyncImportSubs;
    @Autowired
    private RoundupRepository roundupRepository;
    @Autowired
    private EmailService emailService;

    public ConfigController(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
    }


    @PutMapping("copyConfig/{roundupId}")
    public ResponseEntity<String> copyConfig(
            @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
            HttpServletRequest request, @PathVariable String roundupId) throws JSONException, IOException, InterruptedException {

        RRUser user = getUserFromPrincipal(principal);
        JSONObject resp = asyncImportSubs.runCopy(Long.parseLong(roundupId), user);
        if (resp != null && resp.has("success")) {
            return successJsonResponse(resp);
        }
        return errorJsonResponse(resp);
    }

    @Transactional
    @PostMapping("/api/feedback")
    public ResponseEntity<String> feedback(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                           @RequestBody String requestString) {
        RRUser user = getUserFromPrincipal(principal);
        UserFeedback feedback = new UserFeedback(user, requestString, new Date());
        userFeedbackRepository.save(feedback);
        String email = user.getEmailAccount() == null ? "" : user.getEmailAccount().getUsername();
        String reddit = user.getRedditAccount() == null ? "" : user.getRedditAccount().getUsername();
        String msg = feedback.getMessage() +
                "\n\nemail: " + email +
                "\n\nreddit: " + reddit +
                "\n\nuserId: " + user.getId();
        if (!feedbackTo.isBlank()) {
            emailService.sendSimpleMessage(feedbackTo, "Feedback", msg);
        }
        return successJsonResponse();
    }

    @Transactional
    @PutMapping("/api/notifs/{type}")
    public ResponseEntity<String> saveEmail(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                            @PathVariable(name="type") String notificationType, HttpServletResponse response) {
        DeliveryMethod newDeliveryMethod = DeliveryMethod.valueOf(notificationType.toUpperCase(Locale.ROOT));
        DeliveryMethod oldMethod = newDeliveryMethod == DeliveryMethod.REDDIT ? DeliveryMethod.EMAIL : DeliveryMethod.REDDIT;
        if (!"reddit".equalsIgnoreCase(notificationType) && !"email".equalsIgnoreCase(notificationType)) {
            return errorJsonResponse("bad option");
        }
        RRUser user = getUserFromPrincipal(principal);
        DeliveryAccount newUsername = user.getDeliveryAccount(newDeliveryMethod);
        DeliveryAccount oldUsername = user.getDeliveryAccount(oldMethod);
        if (user == null) {
            response.setStatus(HttpStatus.UNAUTHORIZED.value());
            return errorJsonResponse("unauthorized");
        }
        user.setDeliveryMethod(notificationType.toUpperCase());
        user.getConfigs().forEach(config -> {
            config.setUsername(newUsername.getUsername());
        });
        if (oldUsername != null) {
            List<Roundup> roundups = roundupRepository.findByUsername(oldUsername.getUsername());
            roundups.forEach(r -> {
                r.setUsername(newUsername.getUsername());
            });
            roundupRepository.saveAll(roundups);
        }
        configRepository.saveAll(user.getConfigs());
        rrUserRepository.save(user);
        return successJsonResponse();
    }

    @GetMapping("/api/userdata/")
    public ResponseEntity<String> getUserData(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
            HttpServletRequest request) throws JSONException {
        RRUser user = getUserFromPrincipal(principal);
        JSONObject resp = new JSONObject();
        if (user != null) {
            resp.put("displayName", user.getUsername());
            resp.put("userId", user.getId());
            resp.put("accounts", user.getDeliveryAccounts());
            resp.put("entityProvider", user.getProvider());
            resp.put("delivery", user.getDeliveryMethod());
//            resp.put("role", user.getRole().name());
        } else {
//            resp.put("userId", getSessionId());
        }
        spotifyOauthService.buildSpotifyDataResponse(user, getSessionId(), resp);
        return successJsonResponse(jsonService.recursiveConvertToJson(resp));
    }

    @PutMapping("api/userconfig/")
    public ResponseEntity<String> setUserConfig(
            @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
            @RequestBody String requestString,
            HttpServletRequest request) throws JSONException {
        RRUser user = getUserFromPrincipal(principal);
        if (user == null) {
            request.getSession().invalidate();
            return errorJsonResponse("", HttpStatus.UNAUTHORIZED);
        }
        // forward the request to the flask app
        JSONObject resp = null;
        try {
            resp = flaskService.setUserConfig(requestString, user.getId());
        } catch (IOException e) {
            logger.error("Save config error", e);
            return errorJsonResponse("error", null);
        }
        return successJsonResponse(resp);
    }


    @GetMapping("api/userconfig/")
    public ResponseEntity<String> getUserConfig(
            @PathParam("subreddit") String subreddit,
            @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal) throws JSONException {
        RRUser user = getUserFromPrincipal(principal);
        // forward the request to the flask app
        JSONArray resp;
        try {
            resp = flaskService.getUserConfig(user.getId(), subreddit);
        } catch (IOException | NullPointerException e) {
            logger.error("Get config error", e);
            return errorJsonResponse("error", null);
        }
        return successJsonResponse(resp);
    }

    @DeleteMapping("api/userconfig/{configId}")
    public ResponseEntity<String> deleteUserConfig(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                   @PathVariable String configId) throws JSONException {
        RRUser user = getUserFromPrincipal(principal);
        Optional<Config> opt = user.getConfigs()
                .stream()
                .filter(conf -> conf.getId().toString().equals(configId))
                .findFirst();
        if (opt.isEmpty()) {
            logger.error(String.format("Delete config error. Config id [%s] doesn't belong to user [%s]",
                    configId, user.getId().toString()));
            return errorJsonResponse("error", null);
        }

        JSONObject resp;
        try {
            resp = flaskService.deleteUserConfig(configId, user.getId());
        } catch (IOException e) {
            logger.error("Delete config error", e);
            return errorJsonResponse("error", null);
        }
        return successJsonResponse(resp);
    }

    @GetMapping("/api/premade/{subreddit}")
    public ResponseEntity<String> getPremadeConfig(@PathVariable String subreddit,
                                                   @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal)
            throws IOException, JSONException {
        RRUser user = getUserFromPrincipal(principal);
        JSONObject resp = flaskService.getPremade(subreddit, user.getId());
        return successJsonResponse(resp);
    }
}