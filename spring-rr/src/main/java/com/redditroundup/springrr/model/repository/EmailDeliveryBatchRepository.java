package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.EmailDeliveryBatch;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.repository.query.Param;

import javax.persistence.LockModeType;
import java.time.Instant;
import java.time.LocalDate;
import java.util.List;
import java.util.Optional;

public interface EmailDeliveryBatchRepository extends JpaRepository<EmailDeliveryBatch, Long> {
    @Modifying
    @Query(value = "INSERT INTO email_delivery_batch (rruser_id, delivery_date, created_at, updated_at) " +
            "VALUES (:userId, :deliveryDate, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) " +
            "ON CONFLICT (rruser_id, delivery_date) DO NOTHING", nativeQuery = true)
    int insertIfMissing(@Param("userId") Long userId, @Param("deliveryDate") LocalDate deliveryDate);

    Optional<EmailDeliveryBatch> findByUserIdAndDeliveryDate(Long userId, LocalDate deliveryDate);

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("select b from EmailDeliveryBatch b where b.id = :batchId")
    Optional<EmailDeliveryBatch> findLockedWithItemsById(@Param("batchId") Long batchId);

    List<EmailDeliveryBatch> findByClosedAtIsNullAndDeliveryDateBetweenOrderByDeliveryDateAscIdAsc(
            LocalDate from, LocalDate to, Pageable pageable);

    List<EmailDeliveryBatch> findByClosedAtIsNullAndDeliveryDateBeforeOrderByDeliveryDateAscIdAsc(
            LocalDate before, Pageable pageable);

    @Query("select b.id from EmailDeliveryBatch b where b.closedAt is null " +
            "and b.deliveryDate between :from and :to order by b.deliveryDate, b.id")
    Page<Long> findOpenIdsBetween(@Param("from") LocalDate from, @Param("to") LocalDate to,
                                  Pageable pageable);

    @Query("select b.id from EmailDeliveryBatch b where b.closedAt is null " +
            "and b.deliveryDate < :before order by b.deliveryDate, b.id")
    Page<Long> findOldOpenIds(@Param("before") LocalDate before, Pageable pageable);

    @Query("select b.id from EmailDeliveryBatch b where b.closedAt < :cutoff order by b.id")
    List<Long> findClosedIdsBefore(@Param("cutoff") Instant cutoff, Pageable pageable);
}