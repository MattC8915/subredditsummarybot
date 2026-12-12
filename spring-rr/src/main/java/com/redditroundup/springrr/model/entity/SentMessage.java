//package com.redditroundup.springrr.model.entity;
//
//import javax.persistence.*;
//import javax.validation.constraints.NotNull;
//import java.util.Date;
//
//@Entity
//@Table(name="sent_messages")
//public class SentMessage {
//    @Id
//    @GeneratedValue(strategy = GenerationType.SEQUENCE)
//    @Column(name="id", columnDefinition = "serial")
//    private Long id;
//
//    private String username;
//    private String date;
//    private String subject;
//
//    @Column(name="timestamp")
//    @Temporal(TemporalType.TIMESTAMP)
//    private Date timestamp;
//
//
//    public SentMessage(String username, String date, Date timestamp, String subject) {
//        this.username = username;
//        this.date = date;
//        this.timestamp = timestamp;
//        this.subject = subject;
//    }
//
//    public SentMessage() {
//
//    }
//
//    public String getUsername() {
//        return username;
//    }
//
//    public void setUsername(String username) {
//        this.username = username;
//    }
//
//    public String getDate() {
//        return date;
//    }
//
//    public void setDate(String date) {
//        this.date = date;
//    }
//
//    public Date getTimestamp() {
//        return timestamp;
//    }
//
//    public void setTimestamp(Date timestamp) {
//        this.timestamp = timestamp;
//    }
//
//    public String getSubject() {
//        return subject;
//    }
//
//    public void setSubject(String subject) {
//        this.subject = subject;
//    }
//
//    public void setId(Long id) {
//        this.id = id;
//    }
//
//    public Long getId() {
//        return id;
//    }
//}