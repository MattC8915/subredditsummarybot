package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.entity.RedditAccount;
import com.redditroundup.springrr.model.entity.SpotifyData;
import org.springframework.data.jpa.repository.JpaRepository;

public interface SpotifyDataRepository extends JpaRepository<SpotifyData, Long> {

    default SpotifyData findByUserOrSessionId(RRUser rrUser, String sessionId) {
        if (rrUser != null) {
            return findByUser(rrUser);
        } else {
            return findBySessionId(sessionId);
        }
    }
    SpotifyData findByUser(RRUser rrUser);
    SpotifyData findBySessionId(String sessionId);

    void delete(SpotifyData sd);
}