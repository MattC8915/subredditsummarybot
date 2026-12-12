package com.redditroundup.springrr.model.entity;

import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.util.Date;

@Setter
@Getter
@Entity
@Table(
        name="password_reset_code",
        uniqueConstraints = @UniqueConstraint(name="unique_code", columnNames = {"code"})
)
public class PasswordResetCode {

    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    private Long id;

    @ManyToOne()
    RRUser user;

    @Column
    String code;

    @Temporal(value = TemporalType.TIMESTAMP)
    Date timestamp;

}