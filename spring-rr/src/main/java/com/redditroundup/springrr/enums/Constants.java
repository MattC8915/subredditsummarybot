package com.redditroundup.springrr.enums;

import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Configuration;

@Configuration
@Slf4j
public class Constants {
    // PASSWORDS
    public static final int MIN_PASSWORD_LENGTH = 8;
    public static final int MAX_PASSWORD_LENGTH = 100;

    // USERNAMES
    public static final int MIN_USERNAME_LENGTH = 4;
    public static final int MAX_USERNAME_LENGTH = 100;

    public static final String POST_ID_PREFIX = "t3_";
    public static final String COMMENT_ID_PREFIX = "t1_";

    public static String R4R_BASE_URL = "";
    @Value(value = "${base.url}")
    public void setBaseUrl(final String baseUrl) {
        R4R_BASE_URL = baseUrl;
        log.info("Setting base url to {}", R4R_BASE_URL);
    }

    public static String ENVIRONMENT = "";
    @Value(value = "${r4r.app.env}")
    public void setEnvironment(final String environment) {
        ENVIRONMENT = environment;
        log.info("Setting environment to {}", ENVIRONMENT);
    }

    public static String PREMADE_USERNAME = "PREMADEUSERNAME_DEFINITELYUNIQUE";
    public static String OS_POSTS_INDEX = "posts2";
    public static String OS_COMMENTS_INDEX = "comments2";
    public static String OS_USER = System.getenv().getOrDefault("OS_USER", "");
    public static int OS_PORT = Integer.parseInt(System.getenv().getOrDefault("OS_PORT", "9200"));

    // Supply OpenSearch settings through the runtime environment.
    public static String OS_HOST = System.getenv().getOrDefault("OS_HOST", "localhost");
    public static String OS_PASSWORD = System.getenv().getOrDefault("OS_PASSWORD", "");

}