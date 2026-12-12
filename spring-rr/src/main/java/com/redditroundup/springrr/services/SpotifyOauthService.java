package com.redditroundup.springrr.services;

import com.github.scribejava.core.builder.ServiceBuilder;
import com.github.scribejava.core.oauth.OAuth20Service;
import com.redditroundup.springrr.model.entity.OauthToken;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.entity.SpotifyData;
import com.redditroundup.springrr.model.repository.OauthTokenRepository;
import com.redditroundup.springrr.model.repository.SpotifyDataRepository;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.stereotype.Service;

import java.io.IOException;

import static com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;


@Service
@Component
public class SpotifyOauthService {
    final
    HttpService httpService;
    final
    SpotifyDataRepository spotifyDataRepository;
    final
    OauthTokenRepository oauthTokenRepository;

    // Keep in sync with Util.js
    public static final String SPOTIFY_SCOPE = "streaming user-read-email user-read-private user-modify-playback-state" +
            " user-read-playback-state user-read-currently-playing app-remote-control user-top-read " +
            "user-library-read user-library-modify user-read-recently-played";
    public String CALLBACK_PATH = "/spotifySuccess";

    public static String SPOTIFY_AUTH_URL = "https://accounts.spotify.com";
    public static String SPOTIFY_API_URL = "https://api.spotify.com/v1";
    public static String SPOTIFY_USER_ENDPOINT = SPOTIFY_API_URL + "/me";

    @Value(value = "${spotify.client.id}")
    public String CLIENT_ID;

    @Value(value = "${spotify.client.secret}")
    public String CLIENT_SECRET;

    public SpotifyOauthService(HttpService httpService, SpotifyDataRepository spotifyDataRepository, OauthTokenRepository oauthTokenRepository) {
        this.httpService = httpService;
        this.spotifyDataRepository = spotifyDataRepository;
        this.oauthTokenRepository = oauthTokenRepository;
    }

    public OAuth20Service getService() {
        return new ServiceBuilder(CLIENT_ID)
                .apiSecret(CLIENT_SECRET)
                .callback(String.format("%s%s", R4R_BASE_URL, CALLBACK_PATH))
                .defaultScope(SPOTIFY_SCOPE)
                .userAgent("Roundup for Reddit dot com")
                .build(SpotifyApi.instance());
    }

    public SpotifyData getUserInfo(String accessToken, RRUser user, String sesionId) {
        if (accessToken == null) {
            return null;
        }
        SpotifyData existingData = spotifyDataRepository.findByUserOrSessionId(user, sesionId);
        if (existingData == null) {
            existingData = new SpotifyData();
            existingData.setUser(user);
        }
        try {
            JSONObject jsonObject = httpService.get(SPOTIFY_USER_ENDPOINT, accessToken);
            existingData.setDisplayName(jsonObject.getString("display_name"));
            existingData.setEmail(jsonObject.getString("email"));
            existingData.setSpotifyId(jsonObject.getString("id"));
            spotifyDataRepository.save(existingData);
            return existingData;
        } catch (IOException | JSONException e) {
            throw new RuntimeException(e);
        }catch (Exception e) {
            return null;
        }
    }

    public JSONObject buildSpotifyDataResponse(RRUser user, String sessionId, JSONObject obj) throws JSONException {

        OauthToken spotifyAccessToken = oauthTokenRepository.findByUserOrSession(user, sessionId,
                OauthToken.SourceWebsite.SPOTIFY, OauthToken.TokenType.ACCESS_TOKEN);

        if (spotifyAccessToken != null) {
            obj.put("spotifyAccess", spotifyAccessToken.getToken());
            obj.put("spotifyExpires", spotifyAccessToken.getExpirationDate().toInstant().getEpochSecond());
        }

        if (user != null && user.getSpotifyData() != null) {
            obj.put("spotifyUsername", user.getSpotifyData().getDisplayName());
            obj.put("deviceId", user.getSpotifyData().getDeviceId());
        }
        return obj;
    }

}