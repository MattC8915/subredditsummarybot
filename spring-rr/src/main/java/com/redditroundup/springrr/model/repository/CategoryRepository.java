package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.model.entity.Category;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface CategoryRepository extends JpaRepository<Category, Long> {
}