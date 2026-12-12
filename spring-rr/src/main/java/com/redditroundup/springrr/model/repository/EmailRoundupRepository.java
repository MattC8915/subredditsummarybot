package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Roundup;
import org.springframework.data.jpa.repository.EntityGraph;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.Collection;
import java.util.Date;
import java.util.List;

/**
 * Uncached roundup reads for the delivery poller, which must observe newly completed work on every poll.
 */
public interface EmailRoundupRepository extends JpaRepository<Roundup, Long> {
    @EntityGraph(attributePaths = "roundupPosts")
    List<Roundup> findAllByDeliveryConfigIdInAndDate(Collection<Long> deliveryConfigIds, Date date);
}