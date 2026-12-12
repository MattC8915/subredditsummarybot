package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.async.AsyncImportSubs;
import com.redditroundup.springrr.model.entity.OauthToken;
import com.redditroundup.springrr.model.entity.RRUser;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;


public interface OauthTokenRepository  extends JpaRepository<OauthToken, Long> {
    Logger logger = LoggerFactory.getLogger(OauthTokenRepository.class);

    default OauthToken findByUserOrSession(RRUser user, String sessionId, OauthToken.SourceWebsite website, OauthToken.TokenType tokenType) {
        if (user == null) {
            logger.info("User is null, finding token by sessionId {}, {}, {}", sessionId, website, tokenType);
            return findBySessionIdAndWebsiteAndTokenType(sessionId, website, tokenType);
        } else {
            logger.info("Finding token for user {}, {}, {}", user.getId(), website, tokenType);
            return findByUserAndWebsiteAndTokenType(user, website, tokenType);
        }
    }
    OauthToken findBySessionIdAndWebsiteAndTokenType(String sessionId, OauthToken.SourceWebsite website, OauthToken.TokenType tokenType);
    OauthToken findByUserAndWebsiteAndTokenType(RRUser user, OauthToken.SourceWebsite website, OauthToken.TokenType tokenType);
    List<OauthToken> findAllByUserAndWebsite(RRUser user, OauthToken.SourceWebsite website);
    OauthToken findByUserAndToken(RRUser user, String token);
    void deleteAllByUserAndWebsiteAndTokenType(RRUser user, OauthToken.SourceWebsite website, OauthToken.TokenType tokenType);
    void deleteAllByUserAndWebsite(RRUser user, OauthToken.SourceWebsite website);

}