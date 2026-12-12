package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.enums.EntityProvider;
import com.redditroundup.springrr.model.entity.RRUser;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import javax.persistence.LockModeType;
import java.util.Optional;

import java.util.List;

public interface RRUserRepository extends JpaRepository<RRUser, Long> {
    RRUser findByProviderAndProviderUniqueId(EntityProvider provider, String providerUniqueId);
    RRUser findByUsername(String username);
    List<RRUser> findAllByDeliveryMethod(String deliveryMethod);
    Page<RRUser> findAllByDeliveryMethod(String deliveryMethod, Pageable pageable);
    Page<RRUser> findAllByDeliveryMethodOrderByIdAsc(String deliveryMethod, Pageable pageable);

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("select u from RRUser u where u.id = :userId")
    Optional<RRUser> findLockedById(@Param("userId") Long userId);

}