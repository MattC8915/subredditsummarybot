package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import com.redditroundup.springrr.enums.RoundupStatus;
import com.redditroundup.springrr.model.entity.EmailDeliveryBatch;
import com.redditroundup.springrr.model.entity.EmailDeliveryItem;
import com.redditroundup.springrr.model.entity.Roundup;

import java.time.*;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.stream.Collectors;
import org.springframework.stereotype.Component;

@Component
public class EmailDeliveryPolicy {
    public enum Action {
        WAIT,
        SEND_MAIN,
        SEND_FOLLOWUP,
        CLOSE
    }

    public static class Decision {
        private final Action action;
        private final List<EmailDeliveryItem> items;
        private final EmailDeliveryCloseReason closeReason;
        private final boolean closeAfterSend;

        private Decision(Action action, List<EmailDeliveryItem> items, EmailDeliveryCloseReason closeReason,
                         boolean closeAfterSend) {
            this.action = action;
            this.items = items;
            this.closeReason = closeReason;
            this.closeAfterSend = closeAfterSend;
        }

        public Action getAction() {
            return action;
        }

        public List<EmailDeliveryItem> getItems() {
            return items;
        }

        public EmailDeliveryCloseReason getCloseReason() {
            return closeReason;
        }

        public boolean isCloseAfterSend() {
            return closeAfterSend;
        }
    }

    private static final LocalTime PARTIAL_MAIN_TIME = LocalTime.of(23, 30);
    private static final LocalTime FOLLOWUP_CUTOFF_TIME = LocalTime.of(17, 0);

    public Decision evaluate(EmailDeliveryBatch batch, ZonedDateTime now) {
        if (batch.getClosedAt() != null) {
            return waitDecision();
        }

        LocalDate today = now.toLocalDate();
        long age = ChronoUnit.DAYS.between(batch.getDeliveryDate(), today);
        if (age < 0) {
            return waitDecision();
        }
        if (age > 1) {
            return closeDecision(EmailDeliveryCloseReason.EXPIRED);
        }

        if (batch.getMainSentAt() == null) {
            return evaluateMain(batch, now, age);
        }
        return evaluateFollowup(batch, now, age);
    }

    private Decision evaluateMain(EmailDeliveryBatch batch, ZonedDateTime now, long age) {
        List<EmailDeliveryItem> unresolved = unresolvedItems(batch);
        boolean allTerminal = unresolved.stream().allMatch(this::isTerminal);
        List<EmailDeliveryItem> ready = readyItems(unresolved);

        if (age == 0) {
            if (allTerminal) {
                return ready.isEmpty() ? closeDecision(EmailDeliveryCloseReason.ALL_EMPTY)
                        : sendDecision(Action.SEND_MAIN, ready, true);
            }
            if (!now.toLocalTime().isBefore(PARTIAL_MAIN_TIME) && !ready.isEmpty()) {
                return sendDecision(Action.SEND_MAIN, ready, false);
            }
            return waitDecision();
        }

        boolean cutoffReached = !now.toLocalTime().isBefore(FOLLOWUP_CUTOFF_TIME);
        if (cutoffReached) {
            boolean hadReadyContent = !ready.isEmpty();
            ready = completedByCutoff(ready, batch.getDeliveryDate(), now.getZone());
            if (!ready.isEmpty()) {
                return sendDecision(Action.SEND_MAIN, ready, true);
            }
            return closeDecision(allTerminal && !hadReadyContent
                    ? EmailDeliveryCloseReason.ALL_EMPTY : EmailDeliveryCloseReason.EXPIRED);
        }
        if (!ready.isEmpty()) {
            return sendDecision(Action.SEND_MAIN, ready, allTerminal);
        }
        if (allTerminal) {
            return closeDecision(EmailDeliveryCloseReason.ALL_EMPTY);
        }
        return waitDecision();
    }

    private Decision evaluateFollowup(EmailDeliveryBatch batch, ZonedDateTime now, long age) {
        if (age == 0) {
            return waitDecision();
        }

        List<EmailDeliveryItem> eligible = unresolvedItems(batch).stream()
                .filter(EmailDeliveryItem::isFollowupEligible)
                .collect(Collectors.toList());
        boolean allTerminal = eligible.stream().allMatch(this::isTerminal);
        List<EmailDeliveryItem> ready = readyItems(eligible);
        boolean cutoffReached = !now.toLocalTime().isBefore(FOLLOWUP_CUTOFF_TIME);

        if (cutoffReached) {
            ready = completedByCutoff(ready, batch.getDeliveryDate(), now.getZone());
        }
        if (allTerminal) {
            return ready.isEmpty() ? closeDecision(EmailDeliveryCloseReason.COMPLETE)
                    : sendDecision(Action.SEND_FOLLOWUP, ready, true);
        }
        if (cutoffReached) {
            return ready.isEmpty() ? closeDecision(EmailDeliveryCloseReason.COMPLETE)
                    : sendDecision(Action.SEND_FOLLOWUP, ready, true);
        }
        return waitDecision();
    }

    private List<EmailDeliveryItem> unresolvedItems(EmailDeliveryBatch batch) {
        return batch.getItems().stream()
                .filter(item -> item.getDeliveredPart() == null)
                .sorted(Comparator.comparing(EmailDeliveryItem::getConfigId))
                .collect(Collectors.toList());
    }

    private List<EmailDeliveryItem> readyItems(List<EmailDeliveryItem> items) {
        return items.stream().filter(this::hasNonEmptyContent).collect(Collectors.toList());
    }

    private List<EmailDeliveryItem> completedByCutoff(List<EmailDeliveryItem> items,
                                                       LocalDate deliveryDate, ZoneId zone) {
        Instant cutoff = deliveryDate.plusDays(1).atTime(FOLLOWUP_CUTOFF_TIME).atZone(zone).toInstant();
        return items.stream()
                .filter(item -> !item.getRoundup().getCompletedAt().isAfter(cutoff))
                .collect(Collectors.toList());
    }

    private boolean isTerminal(EmailDeliveryItem item) {
        return item.getRoundup() != null && item.getRoundup().getCompletedAt() != null;
    }

    private boolean hasNonEmptyContent(EmailDeliveryItem item) {
        if (!isTerminal(item)) {
            return false;
        }
        Roundup roundup = item.getRoundup();
        return roundup.getStatus() != RoundupStatus.empty
                && roundup.getRoundupPosts() != null
                && !roundup.getRoundupPosts().isEmpty();
    }

    private Decision waitDecision() {
        return new Decision(Action.WAIT, new ArrayList<>(), null, false);
    }

    private Decision closeDecision(EmailDeliveryCloseReason reason) {
        return new Decision(Action.CLOSE, new ArrayList<>(), reason, false);
    }

    private Decision sendDecision(Action action, List<EmailDeliveryItem> items, boolean closeAfterSend) {
        return new Decision(action, new ArrayList<>(items), null, closeAfterSend);
    }
}