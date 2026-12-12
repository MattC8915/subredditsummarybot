package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.enums.MatcherSort;
import com.redditroundup.springrr.enums.MatcherType;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;

@Getter
@Setter
@Entity(name="matcher")
public class Matcher {
    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    @Expose
    @Getter
    private Long id;

    @JoinColumn(name="category_id")
    @ManyToOne()
    private Category category;

    @JoinColumn(name="config_id")
    @ManyToOne
    private Config config;

    @Column(name="min_upvotes")
    private Integer minUpvotes;

    @Column(name="category_combo")
    private String categoryCombo;

    @Column(name="priority")
    @Expose
    private Integer priority;

    @Column(name="display_name")
    @Expose
    private String displayName;

    @Column(name="sort")
    @Enumerated(EnumType.STRING)
    @Expose
    private MatcherSort sort;

    @Column(name="post_limit")
    private Integer postLimit;

    @Column(name="matcher_type")
    @Enumerated(EnumType.STRING)
    @Expose
    MatcherType matcherType;

    @Column(name="display_flair")
    @Expose
    private Boolean displayFlair;

    public Matcher() { }

    public Matcher(Category category, Config config, Integer minUpvotes, String categoryCombo, Integer priority,
                   String displayName, MatcherSort sort, Integer postLimit, MatcherType matcherType,
                   Boolean displayFlair) {
        this.category = category;
        this.config = config;
        this.minUpvotes = minUpvotes;
        this.categoryCombo = categoryCombo;
        this.priority = priority;
        this.displayName = displayName;
        this.sort = sort;
        this.postLimit = postLimit;
        this.matcherType = matcherType;
        this.displayFlair = displayFlair;
    }

}