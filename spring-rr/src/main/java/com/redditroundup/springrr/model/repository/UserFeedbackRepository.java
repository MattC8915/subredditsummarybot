package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Roundup;
import com.redditroundup.springrr.model.entity.UserFeedback;
import org.springframework.data.jpa.repository.JpaRepository;

import javax.persistence.Entity;

public interface UserFeedbackRepository extends JpaRepository<UserFeedback, Long> {

}