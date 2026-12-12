package com.redditroundup.springrr.services;

import com.github.scribejava.core.builder.api.DefaultApi20;

public class RedditApi extends DefaultApi20 {

    static public RedditApi instance() {
        return new RedditApi();
    }

    @Override
    public String getAccessTokenEndpoint() {
        return "https://www.reddit.com/api/v1/access_token";
    }

    @Override
    protected String getAuthorizationBaseUrl() {
        return "https://www.reddit.com/api/v1/authorize";
    }
}