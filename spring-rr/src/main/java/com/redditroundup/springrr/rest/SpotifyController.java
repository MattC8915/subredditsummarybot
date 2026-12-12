package com.redditroundup.springrr.rest;

import com.github.scribejava.core.model.OAuth2AccessToken;
import com.redditroundup.springrr.model.entity.OauthToken;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.entity.SpotifyData;
import com.redditroundup.springrr.model.repository.OauthTokenRepository;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import com.redditroundup.springrr.model.repository.SpotifyDataRepository;
import com.redditroundup.springrr.services.JsonService;
import com.redditroundup.springrr.services.SpotifyOauthService;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.cache.CacheManager;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.stereotype.Controller;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;

import java.io.IOException;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.Date;
import java.util.concurrent.ExecutionException;

import static com.redditroundup.springrr.model.entity.OauthToken.SourceWebsite.SPOTIFY;
import static com.redditroundup.springrr.model.entity.OauthToken.TokenType.*;
import static com.redditroundup.springrr.services.SpotifyOauthService.SPOTIFY_SCOPE;

@Controller
public class SpotifyController extends NavController{
    Logger logger = LoggerFactory.getLogger(SpotifyController.class);

    final OauthTokenRepository oauthTokenRepository;
    final SpotifyOauthService spotifyService;
    final SpotifyDataRepository spotifyDataRepository;

    public SpotifyController(RRUserRepository rrUserRepository, JsonService jsonService,
                             OauthTokenRepository oauthTokenRepository, SpotifyOauthService spotifyService,
                             SpotifyDataRepository spotifyDataRepository, CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
        this.oauthTokenRepository = oauthTokenRepository;
        this.spotifyService = spotifyService;
        this.spotifyDataRepository = spotifyDataRepository;
    }

    @Transactional
    @PutMapping("/spotifyState/{stateVal}")
    public ResponseEntity<String> saveSpotifyOauthState(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                                        @PathVariable String stateVal) {
        RRUser user = getUserFromPrincipal(principal);
        OauthToken oauthState = oauthTokenRepository.findByUserOrSession(user, getSessionId(), SPOTIFY, STATE);
        if (oauthState == null) {
            oauthState = new OauthToken(user, getSessionId(), stateVal, SPOTIFY, STATE, null);
        } else {
            oauthState.setSessionId(getSessionId());
            oauthState.setToken(stateVal);
        }
        oauthTokenRepository.saveAndFlush(oauthState);
        return successJsonResponse();
    }

    @Transactional
    @GetMapping("/spotifySuccess")
    public ModelAndView spotifyCallback(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                        @RequestParam String code, @RequestParam String state,
                                        RedirectAttributes attributes) {
        RRUser user = getUserFromPrincipal(principal);
        try {
            OauthToken existingState = oauthTokenRepository.findByUserOrSession(user, getSessionId(), SPOTIFY, STATE);
            if (existingState == null || !existingState.getToken().equals(state)) {
                throw new IOException("bad state");
            } else {
                oauthTokenRepository.delete(existingState);
            }
            try {
                // Get the access token
                OAuth2AccessToken accessToken = spotifyService.getService().getAccessToken(code);
                saveAccessToken(user, accessToken);
                // make another spotify request
                SpotifyData spotifyData = spotifyService.getUserInfo(accessToken.getAccessToken(), user, getSessionId());
                attributes.addAttribute("spotify_user", spotifyData.getDisplayName());
                attributes.addAttribute("toast", "spotifySuccess");
            } catch (Exception e) {
                logger.warn("hey excep");
                logger.error("", e);
            }
        } catch (IOException e) {
            logger.error(String.format("Error getting SPOTIFY access token for user [%d]", user.getId()), e);
            attributes.addAttribute("toast", "spotifyFailure");
            return navToCorrectLocation(principal, attributes, "/profile", false);
        }
        return navToCorrectLocation(principal, attributes, "prev_location", true);
    }

    /**
     * Persist the given access and refresh tokens
     */
    @Transactional
    public void saveAccessToken(RRUser user, OAuth2AccessToken oauthToken) {
        OauthToken dbAccessToken = oauthTokenRepository.findByUserOrSession(user, getSessionId(), SPOTIFY, ACCESS_TOKEN);
        OauthToken dbRefreshToken = oauthTokenRepository.findByUserOrSession(user, getSessionId(), SPOTIFY, REFRESH_TOKEN);
        Date expiration = Date.from(Instant.now().plus(oauthToken.getExpiresIn(), ChronoUnit.SECONDS));
        // save access token
        if (dbAccessToken == null) {
            logger.info("Saving access token, creating new");
            dbAccessToken = new OauthToken(user, getSessionId(), oauthToken.getAccessToken(), SPOTIFY, ACCESS_TOKEN, expiration);
        } else {
            logger.info("Saving access token, updating existing");
            dbAccessToken.setToken(oauthToken.getAccessToken());
            dbAccessToken.setExpirationDate(expiration);
        }
        oauthTokenRepository.save(dbAccessToken);

        // save refresh token
        if (oauthToken.getRefreshToken() != null) {
            if (dbRefreshToken == null) {
                logger.info("Saving refresh token, creating new");
                dbRefreshToken = new OauthToken(user, getSessionId(), oauthToken.getRefreshToken(), SPOTIFY, REFRESH_TOKEN, null);
            } else {
                logger.info("Saving refresh token, updating existing");
                dbRefreshToken.setToken(oauthToken.getRefreshToken());
            }
            oauthTokenRepository.save(dbRefreshToken);
        }
    }

    @Transactional
    @PutMapping("/spotifyRefresh")
    public ResponseEntity<String> refreshSpotifyToken(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal)
            throws IOException, ExecutionException, InterruptedException, JSONException {
        RRUser user = getUserFromPrincipal(principal);
        OauthToken token = oauthTokenRepository.findByUserOrSession(user, getSessionId(), SPOTIFY, REFRESH_TOKEN);
        if (token == null || token.getToken() == null) {
            return errorJsonResponse();
        } else {
            OAuth2AccessToken newAccessToken = spotifyService.getService().refreshAccessToken(token.getToken(), SPOTIFY_SCOPE);
            if (newAccessToken == null || newAccessToken.getAccessToken() == null) {
                logger.error("Failed to refresh users spotify token: {}", user.getUsername());
                return errorJsonResponse();
            }
            saveAccessToken(user, newAccessToken);
            JSONObject json = spotifyService.buildSpotifyDataResponse(user, getSessionId(), new JSONObject());
            return successJsonResponse(json);
        }
    }

    @PutMapping("/spotifyDevice")
    @Transactional
    public ResponseEntity<String> putDeviceId(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                              @RequestParam String deviceId) {
        RRUser rrUser = getUserFromPrincipal(principal);
        if (rrUser == null) {
            return errorJsonResponse();
        }
        SpotifyData sd = spotifyDataRepository.findByUser(rrUser);
        if (sd != null) {
            sd.setDeviceId(deviceId);
            spotifyDataRepository.save(sd);
        }
        return successJsonResponse();
    }
    @DeleteMapping("/spotifyDevice")
    @Transactional
    public ResponseEntity<String> deleteDeviceId(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                              @RequestParam String deviceId) {
        RRUser rrUser = getUserFromPrincipal(principal);
        SpotifyData sd = spotifyDataRepository.findByUser(rrUser);
        if (sd != null && sd.getDeviceId().equals(deviceId)) {
            sd.setDeviceId(null);
            spotifyDataRepository.save(sd);
        }
        return successJsonResponse();
    }

}