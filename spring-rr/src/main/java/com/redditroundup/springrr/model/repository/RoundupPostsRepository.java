package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.RoundupPost;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

//@Cacheable(value = "roundup_posts", key = "#roundup.config.user.id")
@Cacheable("roundup_posts")
public interface RoundupPostsRepository extends JpaRepository<RoundupPost, Long>, CustomRoundupPostRepository {
    List<RoundupPost> findAllByRoundupId(Long roundupId);
}