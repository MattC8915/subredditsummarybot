package com.redditroundup.springrr.model.entity;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;
import com.google.gson.annotations.Expose;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.Temporal;
import javax.persistence.TemporalType;
import java.io.Serial;
import java.io.Serializable;
import java.util.Date;

@Setter
@Getter
@JsonIgnoreProperties(ignoreUnknown = true)
@JsonDeserialize(as = OsRedditComment.class)
public class OsRedditComment extends OsRedditSuper implements Serializable {
    @Serial
    private static final long serialVersionUID = 2L;

    public String toString() {
        return String.format("[%s] /r/[%s] %s", this.score, this.subreddit, this.title);
    }

    private boolean from_db;

    private boolean from_reddit;

    @Expose
    private boolean is_top_level_comment;

    @Expose
    private boolean is_comment;

    @Expose
    private String id;

    @Expose
    private String title;

    @Expose
    private String permalink;

    @Expose
    private String url;

    @Expose
    @Temporal(TemporalType.DATE)
    private Date created_date;

    @Expose
    @Temporal(TemporalType.DATE)
    private Date last_updated_date;

    @Expose
    private String created_utc;

    @Expose
    private int score;

    @Expose
    private String subreddit;

    @Expose
    private String author;

    @Expose
    private int num_awards;

    @Expose
    private String fullname;

    @Expose
    private String body;

    @Expose
    private String parent_post_id;
    @Expose
    private String parent_flair;
    @Expose
    private String parent_url;
    @Expose
    private String parent_title;


}