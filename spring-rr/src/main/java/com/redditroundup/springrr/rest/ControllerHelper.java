package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.auth.MyUserDetails;
import com.redditroundup.springrr.enums.EntityProvider;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.repository.ConfigRepository;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import com.redditroundup.springrr.services.JsonService;
import org.codehaus.jettison.json.JSONArray;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.cache.Cache;
import org.springframework.cache.CacheManager;
import org.springframework.core.env.Environment;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContext;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static com.redditroundup.springrr.enums.Constants.ENVIRONMENT;
import static com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;

@Service
public class ControllerHelper {
    Logger logger = LoggerFactory.getLogger(ControllerHelper.class);


    @Autowired
    protected ConfigRepository configRepository;

    protected CacheManager cacheManager;
    protected RRUserRepository rrUserRepository;
    protected JsonService jsonService;

    public ControllerHelper(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
        this.rrUserRepository = rrUserRepository;
        this.jsonService = jsonService;
        this.cacheManager = cacheManager;
    }

    public String getSessionId() {
        ServletRequestAttributes attributes = (ServletRequestAttributes) RequestContextHolder.currentRequestAttributes();
        return attributes.getSessionId();
    }

    public RRUser getUserFromPrincipal(OAuth2AuthenticatedPrincipal principal) {
        RRUser user = null;
        if (principal == null) {
            user = getUserFromContext();
        }
        if (user == null && principal != null) {
            String uniqueId = principal.getAttribute("sub");
            if (uniqueId != null) {
                user = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.GOOGLE, uniqueId);
            }
            uniqueId = principal.getAttribute("id");
            if (uniqueId != null) {
                user = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.FACEBOOK, uniqueId);
            }
        }
        MDC.put("user.id", user == null ? "anonymous" : user.getId().toString());
        return user;
    }


    public static final String ROUNDUPS_CACHE_NAME = "roundups";
    public static final String ROUNDUPS2_CACHE_NAME = "roundups2";
    public static final String ROUNDUP_POSTS_CACHE_NAME = "roundup_posts";
    public static List<String> cacheList;
    static {
        cacheList = new ArrayList<>();
        cacheList.add(ROUNDUPS_CACHE_NAME);
        cacheList.add(ROUNDUPS2_CACHE_NAME);
        cacheList.add(ROUNDUP_POSTS_CACHE_NAME);
    }

    public void clearAllCaches() {
        logger.info("CLEARING roundup CACHES");
        for (String str : cacheList) {
            clearCache(str);
        }
    }

    public void clearCache(String cacheName) {
        Cache nextCache = cacheManager.getCache(cacheName);
        if (nextCache != null) {
            logger.info("clearing {}", cacheName);
            nextCache.invalidate();
        }
    }

    public RRUser getUserFromContext() {
        SecurityContext context = SecurityContextHolder.getContext();
        if (context != null) {
            Authentication auth = context.getAuthentication();
            if (auth != null) {
                MyUserDetails userDetails;
                try {
                    userDetails = (MyUserDetails) auth.getPrincipal();
                    if (userDetails != null) {
                        RRUser user = userDetails.getUser();
                        MDC.put("user.id", String.format("[auser: %s]", user.getId().toString()));
                        return rrUserRepository.findByProviderAndProviderUniqueId(user.getProvider(), user.getProviderUniqueId());
                    }
                } catch(ClassCastException e) {
                    // principal is a string for unauthenticated users
                }
            }
        }
        MDC.clear();
        return null;
    }

    public ResponseEntity<String> successJsonResponse() {
        return ResponseEntity.ok("{\"success\": true}");
    }
    public HttpHeaders getHeaders() {
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        return headers;
    }
    public ResponseEntity<String> successJsonResponse(String body) {
        return new ResponseEntity<>(body, getHeaders(), HttpStatus.OK);
    }

    public ResponseEntity<String> successJsonResponse(JSONObject body) throws JSONException {
        return new ResponseEntity<>(jsonService.jsonObjectToString(body), getHeaders(), HttpStatus.OK);
    }

    public ResponseEntity<String> successJsonResponse(JSONArray body) throws JSONException {
        return new ResponseEntity<>(jsonService.jsonArrayToString(body), getHeaders(), HttpStatus.OK);
    }

    public ResponseEntity<String> errorJsonResponse() {
        return errorJsonResponse("error", HttpStatus.INTERNAL_SERVER_ERROR);
    }

    public ResponseEntity<String> errorJsonResponse(String errMsg) {
        return errorJsonResponse(errMsg, HttpStatus.INTERNAL_SERVER_ERROR);
    }
    public ResponseEntity<String> errorJsonResponse(JSONObject errObj) {
        return errorJsonResponse(errObj, HttpStatus.INTERNAL_SERVER_ERROR);
    }

    public ResponseEntity<String> errorJsonResponse(String errorMessage, HttpStatus status) {
        if (status == null) {
            status = HttpStatus.INTERNAL_SERVER_ERROR;
        }
        return ResponseEntity
                .status(status)
                .body(String.format("{\"error\": \"%s\"}", errorMessage)) ;
    }
    public ResponseEntity<String> errorJsonResponse(JSONObject errObject, HttpStatus status) {
        if (status == null) {
            status = HttpStatus.INTERNAL_SERVER_ERROR;
        }
        return ResponseEntity
                .status(status)
                .body(errObject.toString()) ;
    }
}
