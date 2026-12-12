package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Config;
import com.redditroundup.springrr.model.entity.Roundup;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.Date;
import java.util.List;
import java.util.Optional;

@Cacheable("roundups")
public interface RoundupRepository extends JpaRepository<Roundup, Long>, CustomRoundupRepository {
    List<Roundup> findByUsername(String username);
    List<Roundup> findByUsernameAndSubreddit(String username, String subreddit);
    Optional<Roundup> findByIdAndHidden(Long id, boolean hidden);

    List<Roundup> findAllByConfigInAndDate(List<Config> configs, Date date);
}