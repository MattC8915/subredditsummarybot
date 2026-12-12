package com.redditroundup.springrr.model.entity;

import com.redditroundup.springrr.enums.EmailDeliveryPart;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.time.Instant;

@Getter
@Setter
@Entity
@Table(name = "email_delivery_item", uniqueConstraints =
        @UniqueConstraint(name = "email_delivery_item_batch_config_key",
                columnNames = {"delivery_batch_id", "config_id"}))
public class EmailDeliveryItem {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @ManyToOne(fetch = FetchType.LAZY, optional = false)
    @JoinColumn(name = "delivery_batch_id", nullable = false)
    private EmailDeliveryBatch batch;

    @Column(name = "config_id", nullable = false, updatable = false)
    private Long configId;

    @ManyToOne(fetch = FetchType.LAZY)
    @JoinColumn(name = "roundup_id")
    private Roundup roundup;

    @Column(name = "followup_eligible", nullable = false)
    private boolean followupEligible;

    @Enumerated(EnumType.STRING)
    @Column(name = "delivered_part", length = 16)
    private EmailDeliveryPart deliveredPart;

    @Column(name = "delivered_at")
    private Instant deliveredAt;

    @Column(name = "created_at", nullable = false)
    private Instant createdAt;

    @Column(name = "updated_at", nullable = false)
    private Instant updatedAt;

    @PrePersist
    public void initializeTimestamps() {
        Instant now = Instant.now();
        if (createdAt == null) {
            createdAt = now;
        }
        updatedAt = now;
    }

    @PreUpdate
    public void updateTimestamp() {
        updatedAt = Instant.now();
    }
}