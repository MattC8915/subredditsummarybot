package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Subreddit;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface SubredditRepository extends JpaRepository<Subreddit, Long> {
    Subreddit findByNameIgnoreCase(String name);
    List<Subreddit> findAllByNameIn(List<String> name);
    List<Subreddit> findAllByNameContainingIgnoreCase(String name);
}
