package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import com.redditroundup.springrr.services.MyOpenSearchClient;
import com.redditroundup.springrr.services.JsonService;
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
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.servlet.http.HttpServletRequest;
import javax.transaction.Transactional;
import java.util.*;
import java.util.stream.Collectors;

import static com.redditroundup.springrr.enums.Constants.PREMADE_USERNAME;


@RestController
@Transactional
public class ViewRoundupController extends NavController{

    @Autowired
    protected MyOpenSearchClient openSearchClient;

    @Autowired
    protected RoundupRepository roundupRepository;

    @Autowired
    protected RoundupPostsRepository roundupPostsRepository;


    @Autowired
    protected RedditAccountRepository redditAccountRepository;
    @Autowired
    private EmailAccountRepository emailAccountRepository;

    public ViewRoundupController(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
    }


    @GetMapping("api/roundups/{id}")
    public ResponseEntity<String> getSpecificRoundup(@PathVariable String id, HttpServletRequest request) throws Exception {
        clearCacheIfTest(request);
        long p1 = Calendar.getInstance().getTimeInMillis();
        roundupRepository.incrementViewCount(Long.valueOf(id));
        // find matching posts
        List<BareBonesRoundupPost> roundupMatchingPosts = roundupPostsRepository.findAllBareBones(Long.valueOf(id));
        long p2 = Calendar.getInstance().getTimeInMillis();
        logger.info("roundupPost query took {} ms", p2 - p1);
        openSearchClient.attachRedditObjects(roundupMatchingPosts);

        // find unique matchers
        Set<BareBonesMatcher> matchers = roundupMatchingPosts.stream().map(BareBonesRoundupPost::getMatcher).collect(Collectors.toSet());


        JSONObject retObj = new JSONObject();
        retObj.put("posts", roundupMatchingPosts);
        retObj.put("matchers", matchers);
        retObj = jsonService.recursiveConvertToJson(retObj);

        long p4 = Calendar.getInstance().getTimeInMillis();
        logger.info("json serialization took {} ms", p4 - p2);

        logger.info("Request time: {} ms", p4 - p1);

        return successJsonResponse(retObj);
    }


    @GetMapping("/api/roundupsMeta/{id}")
    public ResponseEntity<String> getSpecificRoundupMeta(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                                         @PathVariable String id) throws JSONException {
        RRUser user = getUserFromPrincipal(principal);
        Optional<Roundup> roundupOpt = roundupRepository.findById(Long.valueOf(id));
        if (roundupOpt.isEmpty()) {
            return errorJsonResponse("Not found", HttpStatus.NOT_FOUND);
        }
        Roundup roundup = roundupOpt.get();
//        Hibernate.initialize(roundup);
        if (roundup.getConfig() != null && roundup.getConfig().getUser() != null) {
            roundup.setAuthUserId(roundup.getConfig().getUser().getId());
        } else if (roundup.getConfig() != null && roundup.getConfig().getUsername().contains(PREMADE_USERNAME)) {
            roundup.setAuthUserId(-1L);
        } else if (user != null) {
            roundup.setAuthUserId(user.getId());
        }
        String roundupsString = jsonService.objectToJsonString(roundup);
        return successJsonResponse(roundupsString);
    }

    @PutMapping("api/hideRoundup/{id}")
    public ResponseEntity<String> markRoundupHidden(
            @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
            HttpServletRequest request,
            @PathVariable String id){
        boolean success = false;
        RRUser user = getUserFromPrincipal(principal);
        Optional<Roundup> roundup = roundupRepository.findByIdAndHidden(Long.valueOf(id), false);
        if (roundup.isPresent()) {
            Roundup r = roundup.get();
            boolean isUsersRoundup = Objects.equals(r.getAuthUserId(), user.getId());
            if (!isUsersRoundup) {
                isUsersRoundup = Objects.equals(r.getUsername().toLowerCase(), user.getRedditAccount().getUsername().toLowerCase()) ||
                        Objects.equals(r.getUsername().toLowerCase(), user.getEmailAccount().getUsername().toLowerCase());
            }
            if (isUsersRoundup) {
                logger.info("Hiding roundup {}", id);
                r.setHidden(true);
                roundupRepository.saveAndFlush(r);
                clearCache(ROUNDUPS_CACHE_NAME);
                clearCache(ROUNDUPS2_CACHE_NAME);
                success = true;
            } else {
                // send success response so the roundup is removed from the user's ui
                success = true;
                logger.info("Not this users roundup, doing nothing {}", id);
            }
        } else {
            logger.info("Roundup not found");
        }
        return success ? successJsonResponse() : errorJsonResponse();
    }

    @Autowired
    CacheManager cacheManager;

    @GetMapping("api/roundupsMeta")
    public ResponseEntity<String> getAllAvailableRoundups(
            @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal, HttpServletRequest request)  throws JSONException {
        long startTime = Calendar.getInstance().getTimeInMillis();
        clearCacheIfTest(request);

        final RRUser user = getUserFromPrincipal(principal);
        List<Roundup> roundups = new ArrayList<>();
        if (user == null) {
            // get some example roundups
            roundups = roundupRepository.getExampleRoundups();
        } else {
            List<DeliveryAccount> allAccounts = user.getDeliveryAccounts();
            if (allAccounts != null && !allAccounts.isEmpty()) {
                for (DeliveryAccount d : allAccounts) {
                    roundups.addAll(roundupRepository.getAllRoundups(d.getUsername(), false));
                }
                roundups = roundups.stream()
                        .peek(r -> r.setAuthUserId(user.getId()))
                        .collect(Collectors.toList());
            }
        }
        roundups = roundups.stream()
                .sorted(Comparator.comparing(Roundup::getDate).reversed())
                .collect(Collectors.toList());
        JSONObject subMap = new JSONObject();
        for (Roundup rndup : roundups) {
            JSONObject jsonRoundup = (JSONObject) jsonService.convertToJsonObject(rndup);
            if (subMap.has(rndup.getSubreddit())) {
                JSONArray arr = (JSONArray) subMap.get(rndup.getSubreddit());
                arr.put(jsonRoundup);
            } else {
                subMap.put(rndup.getSubreddit(), new JSONArray().put(jsonRoundup));
            }
        }

        long endTime = Calendar.getInstance().getTimeInMillis();
        logger.info("roundupsMeta request time: {}",endTime - startTime);
        return successJsonResponse(subMap.toString());
    }

    private boolean isTest(HttpServletRequest request) {
        return Boolean.parseBoolean(request.getParameter("shibiibbityboobop"));
    }
    private static final Logger logger = LoggerFactory.getLogger(ViewRoundupController.class);
    private void clearCacheIfTest(HttpServletRequest request) {
        if (isTest(request)) {
            clearAllCaches();
        }
    }


}
