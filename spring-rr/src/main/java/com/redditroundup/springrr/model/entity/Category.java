package com.redditroundup.springrr.model.entity;

import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.util.List;

@Entity
@Getter
@Setter
@Table(name = "category")
public class Category {
    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    private Long id;

    public Category() {
    }

    public Category(Config config, String categoryName) {
        this.config = config;
        this.categoryName = categoryName;
    }

    @ManyToOne
    @JoinColumn
    private Config config;

    @OneToMany(mappedBy = "category")
    List<Matcher> matchers;

    private String categoryName;

}