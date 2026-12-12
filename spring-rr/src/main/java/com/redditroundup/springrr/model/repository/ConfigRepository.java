package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.enums.DayToPost;
import com.redditroundup.springrr.model.entity.Config;
import com.redditroundup.springrr.model.entity.RRUser;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Collection;

public interface ConfigRepository extends JpaRepository<Config, Long> {
    List<Config> findByUser(RRUser user);
    List<Config> findByUserAndDayToPost(RRUser user, DayToPost dayToPost);
    List<Config> findDistinctByUserAndSubreddit(RRUser user, String subreddit);
    List<Config> findByUserIdAndEnabledTrueAndDayToPostInOrderByIdAsc(Long userId,
                                                                      Collection<DayToPost> days);
}