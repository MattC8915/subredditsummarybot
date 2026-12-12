package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.ConfirmationCode;
import com.redditroundup.springrr.model.entity.RRUser;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface ConfirmationCodeRepository extends JpaRepository<ConfirmationCode, Long> {
    ConfirmationCode findByCodeAndUser(String code, RRUser user);
    List<ConfirmationCode> findAllByUser(RRUser user);
    List<ConfirmationCode> findAllByEmail(String email);
}