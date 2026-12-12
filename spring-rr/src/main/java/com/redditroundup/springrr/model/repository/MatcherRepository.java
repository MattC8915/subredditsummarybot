package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Config;
import com.redditroundup.springrr.model.entity.Matcher;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface MatcherRepository extends JpaRepository<Matcher, Long> {
    List<Matcher> findAllByConfig(Config config);
}