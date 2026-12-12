package com.redditroundup.springrr.model.entity;

import com.redditroundup.springrr.enums.DayToPost;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.enums.MailFrequency;
import lombok.Getter;
import lombok.Setter;
import org.hibernate.annotations.ColumnTransformer;

import javax.persistence.*;
import java.util.Date;
import java.util.List;

@Setter
@Getter
@Entity
@Table(name="config")
public class Config {
    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    private Long id;

    @ManyToOne()
    @JoinTable(
            name="rruser_config",
            joinColumns = @JoinColumn(name="config_id", referencedColumnName = "id", nullable = false),
            inverseJoinColumns = @JoinColumn(name="rruser_id", referencedColumnName = "id", nullable = false),
            uniqueConstraints = @UniqueConstraint(name = "unique_rows", columnNames = {"config_id", "rruser_id"})
    )
    private RRUser user;

    private String subreddit;

    @Enumerated(EnumType.STRING)
    private DayToPost dayToPost;

    @Enumerated(EnumType.STRING)
    @ColumnTransformer(write = "?::frequency")
    private MailFrequency mailFrequency;

    @OneToMany(mappedBy = "config")
    List<Category> categories;

    @OneToMany(mappedBy = "config")
    List<Matcher> matchers;

    @Column(name="mailtime")
    private int mailTime;

    @Temporal(TemporalType.TIMESTAMP)
    @Column(name="last_updated")
    private Date lastUpdated;

    @Column
    private String username;

    @Column(nullable = false)
    private boolean enabled;

    public Config() {}

    public Config(RRUser user, String subreddit, DayToPost dayToPost, MailFrequency mailFrequency,
                  List<Category> categories, List<Matcher> matchers, int mailTime,
                  String username, String deliveryMethod) {
        this.user = user;
        this.subreddit = subreddit;
        this.dayToPost = dayToPost;
        this.mailFrequency = mailFrequency;
        this.categories = categories;
        this.matchers = matchers;
        this.mailTime = mailTime;
        this.username = username;
    }

    public String toString() {
        return String.format("%s %s %s", user, subreddit, dayToPost);
    }
}