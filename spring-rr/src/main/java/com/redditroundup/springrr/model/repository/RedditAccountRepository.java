package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.entity.RedditAccount;
import org.springframework.data.jpa.repository.JpaRepository;

public interface RedditAccountRepository extends JpaRepository<RedditAccount, Long> {
    RedditAccount findByUsernameIgnoreCase(String username);
    RedditAccount findByUser(RRUser rrUser);
}