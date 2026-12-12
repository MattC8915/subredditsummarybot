package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.PasswordResetCode;
import com.redditroundup.springrr.model.entity.RRUser;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface PasswordResetCodeRepository extends JpaRepository<PasswordResetCode, Long> {
    PasswordResetCode findByCodeAndUser(String code, RRUser user);
    List<PasswordResetCode> findAllByUser(RRUser user);
}