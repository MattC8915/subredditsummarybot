package com.redditroundup.springrr.model.entity;

import lombok.Getter;
import lombok.Setter;
import org.springframework.context.annotation.Configuration;

import javax.persistence.*;
import java.util.Calendar;
import java.util.Date;

@Setter
@Getter
@Entity
@Table(name="email_confirmation_code",
        uniqueConstraints = @UniqueConstraint(name="unique_code", columnNames = {"code"}))

public class ConfirmationCode {

    @ManyToOne(targetEntity = RRUser.class)
    RRUser user;

    @Column
    String code;

    @Column
    String email;

    @Column(name="timestamp")
    @Temporal(TemporalType.TIMESTAMP)
    private Date timestamp;

    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    private Long id;

    public ConfirmationCode(RRUser user, String code, String email, Date date) {
        this.user = user;
        this.code = code;
        this.email = email;
        this.timestamp = date;
    }

    public ConfirmationCode() {
    }

}