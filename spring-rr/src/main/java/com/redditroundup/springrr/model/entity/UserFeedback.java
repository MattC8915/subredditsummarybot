package com.redditroundup.springrr.model.entity;

import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.util.Date;

@Setter
@Getter
@Entity(name = "user_feedback")
public class UserFeedback {

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    private Long id;

    @JoinColumn(name="user_id")
    @ManyToOne
    private RRUser user;

    @Column
    private String message;

    @Temporal(TemporalType.DATE)
    @Column
    private Date date;

    public UserFeedback(RRUser user, String message, Date date) {
        this.user = user;
        this.message = message;
        this.date = date;
    }
}