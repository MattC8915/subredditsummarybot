package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;
@Getter
@Setter
@Entity
@Table(name="subreddit",
        uniqueConstraints = @UniqueConstraint(name = "unique_subreddit", columnNames = {"name"})
)
public class Subreddit implements Serializable {

    @Serial
    private static final long serialVersionUID = 2L;

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    private Long id;

    @Expose
    String name;

    @Expose
    int numSubscribers;

    @Expose
    String redditFullname;

//    @Expose

    @Column(length = 10000)
    String description;

    @Expose
    String title;

    @Expose
    Boolean over18;

    @Transient
    boolean isNew;

    public Subreddit(String name, int numSubscribers, String redditFullname, Boolean over18, String description,
                     String title, boolean isNew) {
        this.name = name;
        this.numSubscribers = numSubscribers;
        this.description = description;
        this.redditFullname = redditFullname;
        this.over18 = over18;
        this.title = title;
        this.isNew = isNew;
    }

    public Subreddit() {

    }

    public boolean isNew() {
        return isNew;
    }

    public void setNew(boolean aNew) {
        isNew = aNew;
    }

    public String toString() {
        return this.name;
    }
}