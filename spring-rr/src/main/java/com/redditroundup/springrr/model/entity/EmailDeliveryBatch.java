package com.redditroundup.springrr.model.entity;

import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.time.Instant;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;

@Getter
@Setter
@Entity
@Table(name = "email_delivery_batch", uniqueConstraints =
        @UniqueConstraint(name = "email_delivery_batch_user_date_key",
                columnNames = {"rruser_id", "delivery_date"}))
public class EmailDeliveryBatch {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @ManyToOne(fetch = FetchType.LAZY, optional = false)
    @JoinColumn(name = "rruser_id", nullable = false)
    private RRUser user;

    @Column(name = "delivery_date", nullable = false)
    private LocalDate deliveryDate;

    @Column(name = "main_sent_at")
    private Instant mainSentAt;

    @Column(name = "followup_sent_at")
    private Instant followupSentAt;

    @Column(name = "closed_at")
    private Instant closedAt;

    @Enumerated(EnumType.STRING)
    @Column(name = "close_reason", length = 32)
    private EmailDeliveryCloseReason closeReason;

    @Column(name = "created_at", nullable = false)
    private Instant createdAt;

    @Column(name = "updated_at", nullable = false)
    private Instant updatedAt;

    @OneToMany(mappedBy = "batch", cascade = CascadeType.ALL, orphanRemoval = true)
    @OrderBy("id ASC")
    private List<EmailDeliveryItem> items = new ArrayList<>();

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

    public void addItem(EmailDeliveryItem item) {
        item.setBatch(this);
        items.add(item);
    }
}