package com.redditroundup.springrr.services;

import com.github.scribejava.core.builder.api.DefaultApi20;

import static com.redditroundup.springrr.services.SpotifyOauthService.SPOTIFY_AUTH_URL;

public class SpotifyApi extends DefaultApi20 {

    static public SpotifyApi instance() {
        return new SpotifyApi();
    }

    @Override
    public String getAccessTokenEndpoint() {
        return SPOTIFY_AUTH_URL + "/api/token";
    }

    @Override
    protected String getAuthorizationBaseUrl() {
        return SPOTIFY_AUTH_URL + "/authorize";
    }
}