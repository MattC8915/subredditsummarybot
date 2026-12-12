package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serializable;
import java.util.Date;

@Setter
@Getter
@Entity
@Table(name = "oauth_tokens", uniqueConstraints = @UniqueConstraint(name = "unique_tokens", columnNames = {"user_id", "website", "token_type"}))
public class OauthToken implements Serializable {

    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    private Long id;

    @ManyToOne(optional = true)
    RRUser user;

    @Column(name = "session_id")
    String sessionId;

    @Expose
    String token;

    @Enumerated(EnumType.STRING)
    SourceWebsite website;

    @Column(name = "token_type")
    @Enumerated(EnumType.STRING)
    @Expose
    TokenType tokenType;

    @Column
    @Temporal(TemporalType.TIMESTAMP)
    @Expose
    Date expirationDate;

    public OauthToken() {}

    public OauthToken(RRUser user, String token, SourceWebsite website, TokenType tokenType, Date expirationDate) {
        this.user = user;
        this.token = token;
        this.website = website;
        this.tokenType = tokenType;
        this.expirationDate = expirationDate;
    }
    public OauthToken(RRUser user, String sessionId, String token, SourceWebsite website, TokenType tokenType, Date expirationDate) {
        this.user = user;
        if (user == null) {
            this.sessionId = sessionId;
        }
        this.token = token;
        this.website = website;
        this.tokenType = tokenType;
        this.expirationDate = expirationDate;
    }
    public OauthToken(String sessionId, String token, SourceWebsite website, TokenType tokenType, Date expirationDate) {
        this.sessionId = sessionId;
        this.token = token;
        this.website = website;
        this.tokenType = tokenType;
        this.expirationDate = expirationDate;
    }

    public enum TokenType {
        ACCESS_TOKEN,
        REFRESH_TOKEN,
        STATE,
    }

    public enum SourceWebsite {
        SPOTIFY,
        REDDIT
    }
}