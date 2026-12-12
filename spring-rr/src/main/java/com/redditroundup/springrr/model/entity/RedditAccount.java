package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.enums.DeliveryMethod;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serial;
import java.util.List;

@Entity
@Table(name="reddit_accounts")
public class RedditAccount implements DeliveryAccount{
    @Serial
    private static final long serialVersionUID = 2L;

    @Expose
    Boolean isVerified = false;

    @Expose
    @Column(unique = true)
    String username;

    @OneToOne()
    @JoinColumn
    RRUser user;

    @Getter
    @Setter
    @ManyToMany(fetch = FetchType.EAGER, cascade = CascadeType.REMOVE)
    @JoinTable(
            name="reddit_subscribed",
            joinColumns = @JoinColumn(name = "reddit_id", referencedColumnName = "id"),
            inverseJoinColumns = @JoinColumn(name = "sub_id", referencedColumnName = "id"),
            uniqueConstraints = @UniqueConstraint(name = "unique_subscribe", columnNames = {"reddit_id", "sub_id"})
    )
    @Expose
    List<Subreddit> subscribedTo;

    @Getter
    @Setter
    @Expose
    @Column(name = "error")
    String messageError;

    @Transient
    @Expose
    DeliveryMethod deliveryMethod = DeliveryMethod.REDDIT;

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    @Column(name="id")
    private Long id;

    public RedditAccount(RRUser user, String username) {
        this.user = user;
        this.username = username;
    }

    public RedditAccount() {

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