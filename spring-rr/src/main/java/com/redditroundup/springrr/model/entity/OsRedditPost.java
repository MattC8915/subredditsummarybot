package com.redditroundup.springrr.model.entity;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;
import com.google.gson.JsonArray;
import com.google.gson.annotations.Expose;
import lombok.Data;
import lombok.Getter;
import lombok.Setter;
import org.springframework.stereotype.Indexed;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;
import java.util.Date;
import java.util.List;

@Setter
@Getter
@JsonIgnoreProperties(ignoreUnknown = true)
@JsonDeserialize(as = OsRedditPost.class)
public class OsRedditPost extends OsRedditSuper implements Serializable {

    @Serial
    private static final long serialVersionUID = 2L;

    @Expose
    private boolean from_db;

    @Expose
    private boolean from_reddit;

    @Expose
    private boolean is_top_level_comment;

    @Expose
    private String link_flair_text;

    @Expose
    private String last_updated;

    @Expose
    private String upvote_ratio;

    @Expose
    private String author;

    @Expose
    private int num_awards;

    @Expose
    private String title;

    @Expose
    private String body;

    @Expose
    private String subreddit;

    @Expose
    private String url;

    @Expose
    private int score;

    @Expose
    private int num_comments;

    @Expose
    private String parent_post;

    @Expose
    private List<String> awards;

    @Expose
    private boolean is_comment;

    @Expose
    private String id;

    @Expose
    private String fullname;

    @Expose
    private String created_date;

    @Expose
    private String created_utc;

    @Expose
    @Temporal(TemporalType.DATE)
    private Date last_updated_date;

    @Expose
    private String permalink;

    @Expose
    private String selftext;

    @Expose
    private String custom_embed;

    @Expose
    private MediaEmbed media_embed;

    public String toString() {
        return String.format("[%s] /r/[%s] %s", this.score, this.subreddit, this.title);
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class MediaEmbed implements Serializable {
        @Expose
        public String event_id;

        @Expose
        public Oembed oembed;

        @Expose
        public RedditVideo reddit_video;

        @Expose
        public long t_height;

        @Expose
        public long t_width;

        @Expose
        public String t_url;

        @Expose
        public String type;

    }
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class Oembed  implements Serializable{
        @Expose
        public  String author_name;

        @Expose
        public String author_url;

        @Expose
        public long cache_age;

        @Expose
        public String description;

        @Expose
        public long height;

        // TODO html not exposed. Good or bad? Saves bandwidth probably
//        @Expose
        public String html;

        @Expose
        public float mean_alpha;

        @Expose
        public String provider_name;

        @Expose
        public String provider_url;

        @Expose
        public long thumbnail_width;

        @Expose
        public long thumbnail_height;

        @Expose
        public String thumbnail_url;

        @Expose
        public String title;

        @Expose
        public String type;

        @Expose
        public String url;

        @Expose
        public String version;

        @Expose
        public long width;
    }
    @JsonIgnoreProperties(ignoreUnknown = true)
    public static class RedditVideo implements Serializable {
        @Expose
        public long bitrate_kbps;

        @Expose
        public String dash_url;

        @Expose
        long duration;

        @Expose
        String fallback_url;

        @Expose
        public boolean has_audio;

        @Expose
        public long height;

        @Expose
        public  String hls_url;

        @Expose
        public boolean is_gif;

        @Expose
        public String scrubber_media_url;

        @Expose
        public String transcoding_message;

        @Expose
        public String transcoding_status;

        @Expose
        public long width;
    }

}
