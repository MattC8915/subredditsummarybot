package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.enums.DeliveryMethod;

import javax.persistence.*;

@Entity
@Table(name="email_accounts")
public class EmailAccount implements DeliveryAccount{
    @Expose
    Boolean isVerified = false;

    @Expose
    @Column(unique = true)
    String username;

    @OneToOne()
    @JoinColumn
    RRUser user;

    @Expose
    @Transient
    DeliveryMethod deliveryMethod = DeliveryMethod.EMAIL;

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    @Column(name="id")
    private Long id;

    public EmailAccount(RRUser user, String username) {
        this.user = user;
        this.username = username;
    }

    public EmailAccount() {

    }

    @Override
    public Boolean getVerified() {
        return isVerified;
    }

    @Override
    public void setVerified(Boolean verified) {
        isVerified = verified;
    }

    @Override
    public String getUsername() {
        return username;
    }

    @Override
    public void setUsername(String username) {
        this.username = username;
    }

    @Override
    public RRUser getUser() {
        return user;
    }

    @Override
    public void setUser(RRUser user) {
        this.user = user;
    }

    @Override
    public DeliveryMethod getDeliveryMethod() {
        return deliveryMethod;
    }

    @Override
    public Long getId() {
        return id;
    }

    @Override
    public void setId(Long id) {
        this.id = id;
    }
}