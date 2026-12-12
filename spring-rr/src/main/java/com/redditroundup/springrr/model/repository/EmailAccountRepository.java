package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.EmailAccount;
import org.springframework.data.jpa.repository.JpaRepository;

public interface EmailAccountRepository extends JpaRepository<EmailAccount, Long> {
    EmailAccount findByUsernameIgnoreCase(String username);
}