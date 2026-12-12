package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.enums.MailFrequency;
import com.redditroundup.springrr.enums.RoundupStatus;
import lombok.Data;
import lombok.Getter;
import lombok.Setter;
import org.hibernate.annotations.ColumnTransformer;
import org.hibernate.annotations.Fetch;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;
import java.time.Instant;
import java.util.Date;
import java.util.List;
import java.util.Set;

import static com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;


@Getter
@Setter
@Data
@Entity
@Table(name = "roundup")
public class Roundup implements Serializable {

    @Serial
    private static final long serialVersionUID = 1L;

    @Id
    @Column(name = "id", nullable = false)
    @Expose
    @GeneratedValue(strategy=GenerationType.SEQUENCE)
    private Long id;

    @Column(name = "date")
    @Expose
    @Temporal(TemporalType.DATE)
    private Date date;

    @Column(name = "username")
    @Expose
    private String username;

    @Column(name = "subreddit")
    @Expose
    private String subreddit;

    @OneToMany(mappedBy = "roundup", fetch = FetchType.LAZY)
//    @ManyToMany(mappedBy = "roundup", fetch = FetchType.LAZY)
    private Set<RoundupPost> roundupPosts;

    @Enumerated(EnumType.STRING)
    @ColumnTransformer(write = "?::roundup_status")
    private RoundupStatus status;

    @Enumerated(EnumType.STRING)
    @ColumnTransformer(write = "?::frequency")
    private MailFrequency frequency;

    @JoinColumn(name="config_id")
    @ManyToOne(fetch = FetchType.EAGER)
    private Config config;

    @Column(name = "completed_at")
    private Instant completedAt;

    @Column(name = "delivery_config_id", updatable = false)
    private Long deliveryConfigId;

    @Column(name = "hidden")
    @Expose
    private boolean hidden;

    @Column
    @Expose
    private int views;

    @Transient
    @Expose
    Long authUserId;

    public String toString() {
        return String.format("%s roundup for %s on [%s]", username, subreddit, date);
    }

    public int hashCode() {
        return toString().hashCode();

    }
    public String getUrl() {
        return String.format("%s/roundups/%s", R4R_BASE_URL, id);
    }
}