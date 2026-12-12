package com.redditroundup.springrr.model.repository;

import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import com.redditroundup.springrr.enums.EmailDeliveryPart;
import com.redditroundup.springrr.model.entity.EmailDeliveryBatch;
import com.redditroundup.springrr.model.entity.EmailDeliveryItem;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;

import static org.assertj.core.api.Assertions.assertThat;

class EmailDeliveryRepositoryTest {
    @Test
    void batchOwnsImmutableConfigSnapshotItems() {
        EmailDeliveryBatch batch = new EmailDeliveryBatch();
        batch.setDeliveryDate(LocalDate.of(2026, 7, 19));
        EmailDeliveryItem item = new EmailDeliveryItem();
        item.setConfigId(42L);

        batch.addItem(item);
        batch.initializeTimestamps();
        item.initializeTimestamps();

        assertThat(item.getBatch()).isSameAs(batch);
        assertThat(batch.getItems()).containsExactly(item);
        assertThat(item.getConfigId()).isEqualTo(42L);
        assertThat(batch.getCreatedAt()).isNotNull();
        assertThat(item.getCreatedAt()).isNotNull();
        assertThat(item.getDeliveredPart()).isNull();
        assertThat(item.isFollowupEligible()).isFalse();
    }

    @Test
    void deliveryPartNamesMatchDatabaseConstraints() {
        assertThat(EmailDeliveryPart.values())
                .extracting(Enum::name)
                .containsExactly("MAIN", "FOLLOW_UP");
    }

    @Test
    void closeReasonNamesMatchDatabaseConstraints() {
        assertThat(EmailDeliveryCloseReason.values())
                .extracting(Enum::name)
                .containsExactly("ALL_EMPTY", "COMPLETE", "EXPIRED", "CONSENT_REVOKED",
                        "NO_VERIFIED_EMAIL");
    }
}