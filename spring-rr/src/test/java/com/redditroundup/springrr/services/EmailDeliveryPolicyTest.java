package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import com.redditroundup.springrr.enums.RoundupStatus;
import com.redditroundup.springrr.model.entity.EmailDeliveryBatch;
import com.redditroundup.springrr.model.entity.EmailDeliveryItem;
import com.redditroundup.springrr.model.entity.Roundup;
import com.redditroundup.springrr.model.entity.RoundupPost;
import org.junit.jupiter.api.Test;

import java.time.*;
import java.util.Collections;
import java.util.HashSet;

import static org.assertj.core.api.Assertions.assertThat;

class EmailDeliveryPolicyTest {
    private final EmailDeliveryPolicy policy = new EmailDeliveryPolicy();
    private final ZoneId zone = ZoneId.of("America/New_York");

    @Test
    void allTerminalContentSendsMainImmediately() {
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19), readyItem(1, "python", instant("2026-07-19T18:00:00Z")));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-07-19T15:00:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.SEND_MAIN);
        assertThat(decision.getItems()).hasSize(1);
        assertThat(decision.isCloseAfterSend()).isTrue();
    }

    @Test
    void partialMainWaitsUntilElevenThirty() {
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19),
                readyItem(1, "python", instant("2026-07-19T18:00:00Z")), missingItem(2));

        assertThat(policy.evaluate(batch, time("2026-07-19T23:29:59-04:00")).getAction())
                .isEqualTo(EmailDeliveryPolicy.Action.WAIT);
        assertThat(policy.evaluate(batch, time("2026-07-19T23:30:00-04:00")).getAction())
                .isEqualTo(EmailDeliveryPolicy.Action.SEND_MAIN);
    }

    @Test
    void recoveredMainSendsAsSoonAsContentExists() {
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19),
                readyItem(1, "python", instant("2026-07-20T11:55:00Z")), missingItem(2));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-07-20T08:00:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.SEND_MAIN);
        assertThat(decision.isCloseAfterSend()).isFalse();
    }

    @Test
    void cutoffIncludesFiveOClockAndExcludesLaterCompletion() {
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19),
                readyItem(1, "at-cutoff", instant("2026-07-20T21:00:00Z")),
                readyItem(2, "after-cutoff", instant("2026-07-20T21:00:01Z")));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-07-20T17:17:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.SEND_MAIN);
        assertThat(decision.getItems()).extracting(EmailDeliveryItem::getConfigId).containsExactly(1L);
        assertThat(decision.isCloseAfterSend()).isTrue();
    }

    @Test
    void followupWaitsForNextDayThenSendsNewlyReadyItems() {
        EmailDeliveryItem main = readyItem(1, "main", instant("2026-07-19T18:00:00Z"));
        main.setDeliveredPart(com.redditroundup.springrr.enums.EmailDeliveryPart.MAIN);
        main.setDeliveredAt(instant("2026-07-20T03:30:00Z"));
        EmailDeliveryItem late = readyItem(2, "late", instant("2026-07-20T12:00:00Z"));
        late.setFollowupEligible(true);
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19), main, late);
        batch.setMainSentAt(instant("2026-07-20T03:30:00Z"));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-07-20T08:30:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.SEND_FOLLOWUP);
        assertThat(decision.getItems()).containsExactly(late);
        assertThat(decision.isCloseAfterSend()).isTrue();
    }

    @Test
    void followupAfterCutoffClosesWithoutSendingContentCompletedAtFiveOhOne() {
        EmailDeliveryItem main = readyItem(1, "main", instant("2026-07-19T18:00:00Z"));
        main.setDeliveredPart(com.redditroundup.springrr.enums.EmailDeliveryPart.MAIN);
        main.setDeliveredAt(instant("2026-07-20T03:30:00Z"));
        EmailDeliveryItem tooLate = readyItem(2, "too-late", instant("2026-07-20T21:01:00Z"));
        tooLate.setFollowupEligible(true);
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 7, 19), main, tooLate);
        batch.setMainSentAt(instant("2026-07-20T03:30:00Z"));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-07-20T17:17:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.CLOSE);
        assertThat(decision.getItems()).isEmpty();
        assertThat(decision.getCloseReason()).isEqualTo(EmailDeliveryCloseReason.COMPLETE);
    }

    @Test
    void allEmptyClosesWithoutEmailAndOldBatchExpires() {
        EmailDeliveryBatch empty = batch(LocalDate.of(2026, 7, 19), emptyItem(1));
        EmailDeliveryBatch old = batch(LocalDate.of(2026, 7, 18), readyItem(2, "old", instant("2026-07-18T18:00:00Z")));

        assertThat(policy.evaluate(empty, time("2026-07-19T15:00:00-04:00")).getCloseReason())
                .isEqualTo(EmailDeliveryCloseReason.ALL_EMPTY);
        assertThat(policy.evaluate(old, time("2026-07-20T08:00:00-04:00")).getCloseReason())
                .isEqualTo(EmailDeliveryCloseReason.EXPIRED);
    }

    @Test
    void daylightSavingTransitionStillTreatsPreviousCalendarDayAsRecovery() {
        EmailDeliveryBatch batch = batch(LocalDate.of(2026, 3, 8),
                readyItem(1, "dst", instant("2026-03-09T11:00:00Z")), missingItem(2));

        EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, time("2026-03-09T08:00:00-04:00"));

        assertThat(decision.getAction()).isEqualTo(EmailDeliveryPolicy.Action.SEND_MAIN);
    }

    private EmailDeliveryBatch batch(LocalDate date, EmailDeliveryItem... items) {
        EmailDeliveryBatch batch = new EmailDeliveryBatch();
        batch.setDeliveryDate(date);
        for (EmailDeliveryItem item : items) {
            batch.addItem(item);
        }
        return batch;
    }

    private EmailDeliveryItem readyItem(long configId, String subreddit, Instant completedAt) {
        EmailDeliveryItem item = missingItem(configId);
        Roundup roundup = new Roundup();
        roundup.setSubreddit(subreddit);
        roundup.setCompletedAt(completedAt);
        roundup.setRoundupPosts(new HashSet<>(Collections.singletonList(new RoundupPost())));
        item.setRoundup(roundup);
        return item;
    }

    private EmailDeliveryItem emptyItem(long configId) {
        EmailDeliveryItem item = missingItem(configId);
        Roundup roundup = new Roundup();
        roundup.setCompletedAt(instant("2026-07-19T18:00:00Z"));
        roundup.setStatus(RoundupStatus.empty);
        roundup.setRoundupPosts(Collections.emptySet());
        item.setRoundup(roundup);
        return item;
    }

    private EmailDeliveryItem missingItem(long configId) {
        EmailDeliveryItem item = new EmailDeliveryItem();
        item.setConfigId(configId);
        return item;
    }

    private ZonedDateTime time(String value) {
        return ZonedDateTime.parse(value).withZoneSameInstant(zone);
    }

    private Instant instant(String value) {
        return Instant.parse(value);
    }
}