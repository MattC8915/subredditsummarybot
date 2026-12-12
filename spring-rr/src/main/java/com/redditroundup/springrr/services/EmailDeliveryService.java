package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.DayToPost;
import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import com.redditroundup.springrr.enums.EmailDeliveryPart;
import com.redditroundup.springrr.enums.RoundupStatus;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import javax.mail.MessagingException;
import javax.persistence.EntityManager;
import java.sql.Date;
import java.time.*;
import java.util.*;
import java.util.function.Function;
import java.util.stream.Collectors;

@Service
public class EmailDeliveryService {
    private static final Logger log = LoggerFactory.getLogger(EmailDeliveryService.class);

    private final EmailDeliveryBatchRepository batchRepository;
    private final ConfigRepository configRepository;
    private final RRUserRepository userRepository;
    private final EmailRoundupRepository emailRoundupRepository;
    private final EmailService emailService;
    private final EmailDeliveryPolicy policy;
    private final PlatformTransactionManager transactionManager;
    private final EntityManager entityManager;
    private final Clock clock;
    private final boolean enabled;
    private final LocalDate activationDate;
    private final int pageSize;
    private final int transactionTimeoutSeconds;
    private final String environment;

    public EmailDeliveryService(EmailDeliveryBatchRepository batchRepository,
                                ConfigRepository configRepository,
                                RRUserRepository userRepository,
                                EmailRoundupRepository emailRoundupRepository,
                                EmailService emailService,
                                EmailDeliveryPolicy policy,
                                PlatformTransactionManager transactionManager,
                                EntityManager entityManager,
                                Clock clock,
                                @Value("${email.delivery.ledger.enabled:true}") boolean enabled,
                                @Value("${email.delivery.ledger.activation-date:1970-01-01}") String activationDate,
                                @Value("${email.delivery.candidate-page-size:200}") int pageSize,
                                @Value("${email.delivery.transaction-timeout-seconds:90}") int transactionTimeoutSeconds,
                                @Value("${r4r.app.env:mac}") String environment) {
        this.batchRepository = batchRepository;
        this.configRepository = configRepository;
        this.userRepository = userRepository;
        this.emailRoundupRepository = emailRoundupRepository;
        this.emailService = emailService;
        this.policy = policy;
        this.transactionManager = transactionManager;
        this.entityManager = entityManager;
        this.clock = clock;
        this.enabled = enabled;
        this.activationDate = LocalDate.parse(activationDate);
        this.pageSize = pageSize;
        this.transactionTimeoutSeconds = transactionTimeoutSeconds;
        this.environment = environment;
    }

    public void runScheduledPoll() {
        if (!enabled || !"vps".equals(environment)) {
            log.info("Email delivery ledger disabled for environment={}", environment);
            return;
        }

        ZonedDateTime runTime = ZonedDateTime.now(clock);
        LocalDate today = runTime.toLocalDate();
        LocalDate yesterday = today.minusDays(1);

        if (!today.isBefore(activationDate)) {
            for (RRUser user : collectPages(pageable ->
                    userRepository.findAllByDeliveryMethodOrderByIdAsc("EMAIL", pageable))) {
                try {
                    createSnapshot(user.getId(), today);
                } catch (RuntimeException exception) {
                    log.error("Email snapshot failed userId={} deliveryDate={}", user.getId(), today,
                            exception);
                }
            }
        }

        LinkedHashSet<Long> candidateIds = new LinkedHashSet<>(collectPages(pageable ->
                batchRepository.findOpenIdsBetween(yesterday, today, pageable)));
        candidateIds.addAll(collectPages(pageable -> batchRepository.findOldOpenIds(yesterday, pageable)));
        for (Long batchId : candidateIds) {
            try {
                processBatch(batchId);
            } catch (RuntimeException exception) {
                log.error("Email batch failed batchId={}", batchId, exception);
            }
        }

        Instant retentionCutoff = runTime.minusDays(30).toInstant();
        newTransaction().executeWithoutResult(status -> {
            List<Long> expired = batchRepository.findClosedIdsBefore(retentionCutoff,
                    PageRequest.of(0, pageSize * 5));
            if (expired != null && !expired.isEmpty()) {
                batchRepository.deleteAllByIdInBatch(expired);
            }
        });
    }

    Long createSnapshot(Long userId, LocalDate deliveryDate) {
        return newTransaction().execute(status -> {
            int inserted = batchRepository.insertIfMissing(userId, deliveryDate);
            EmailDeliveryBatch batch = batchRepository.findByUserIdAndDeliveryDate(userId, deliveryDate)
                    .orElseThrow(() -> new IllegalStateException("Delivery batch insert was not visible"));
            if (inserted == 0) {
                return batch.getId();
            }

            DayToPost weekday = DayToPost.valueOf(deliveryDate.getDayOfWeek().name().toLowerCase());
            List<Config> configs = configRepository.findByUserIdAndEnabledTrueAndDayToPostInOrderByIdAsc(
                    userId, Arrays.asList(DayToPost.daily, weekday));
            for (Config config : configs) {
                EmailDeliveryItem item = new EmailDeliveryItem();
                item.setConfigId(config.getId());
                batch.addItem(item);
            }
            batchRepository.saveAndFlush(batch);
            return batch.getId();
        });
    }

    void processBatch(Long batchId) {
        newTransaction().executeWithoutResult(status -> {
            EmailDeliveryBatch unlocked = batchRepository.findById(batchId).orElse(null);
            if (unlocked == null) {
                return;
            }
            RRUser user = userRepository.findLockedById(unlocked.getUser().getId()).orElse(null);
            if (user == null) {
                return;
            }
            EmailDeliveryBatch batch = batchRepository.findLockedWithItemsById(batchId).orElse(null);
            if (batch == null || batch.getClosedAt() != null) {
                return;
            }

            ZonedDateTime evaluatedAt = ZonedDateTime.now(clock);
            if (batch.getDeliveryDate().isBefore(activationDate)) {
                closeBatch(batch, evaluatedAt.toInstant(), EmailDeliveryCloseReason.EXPIRED);
                return;
            }
            if (!user.isEnabled() || !"EMAIL".equalsIgnoreCase(user.getDeliveryMethod())) {
                closeBatch(batch, evaluatedAt.toInstant(), EmailDeliveryCloseReason.CONSENT_REVOKED);
                return;
            }
            if (user.getEmailAccount() == null || !Boolean.TRUE.equals(user.getEmailAccount().getVerified())) {
                closeBatch(batch, evaluatedAt.toInstant(), EmailDeliveryCloseReason.NO_VERIFIED_EMAIL);
                return;
            }

            associateRoundups(batch);
            EmailDeliveryPolicy.Decision decision = policy.evaluate(batch, evaluatedAt);
            log.info("Email delivery decision batchId={} userId={} deliveryDate={} decision={} eligible={} " +
                            "mainSent={} followupSent={}", batch.getId(), user.getId(), batch.getDeliveryDate(),
                    decision.getAction(), decision.getItems().size(), batch.getMainSentAt() != null,
                    batch.getFollowupSentAt() != null);
            if (decision.getAction() == EmailDeliveryPolicy.Action.WAIT) {
                return;
            }
            if (decision.getAction() == EmailDeliveryPolicy.Action.CLOSE) {
                closeBatch(batch, evaluatedAt.toInstant(), decision.getCloseReason());
                return;
            }

            EmailDeliveryPart part = decision.getAction() == EmailDeliveryPolicy.Action.SEND_MAIN
                    ? EmailDeliveryPart.MAIN : EmailDeliveryPart.FOLLOW_UP;
            List<Roundup> roundups = decision.getItems().stream()
                    .map(EmailDeliveryItem::getRoundup).collect(Collectors.toList());
            entityManager.flush();
            try {
                emailService.sendRoundupMessage(user.getEmailAccount().getUsername(), roundups,
                        batch.getDeliveryDate(), part);
            } catch (MessagingException exception) {
                throw new EmailDeliveryException("SMTP rejected delivery", exception);
            }

            Instant acknowledgedAt = evaluatedAt.toInstant();
            for (EmailDeliveryItem item : decision.getItems()) {
                item.setDeliveredPart(part);
                item.setDeliveredAt(acknowledgedAt);
                item.getRoundup().setStatus(RoundupStatus.super_good);
            }
            if (part == EmailDeliveryPart.MAIN) {
                batch.setMainSentAt(acknowledgedAt);
                if (!decision.isCloseAfterSend()) {
                    batch.getItems().stream()
                            .filter(item -> item.getDeliveredPart() == null)
                            .filter(item -> item.getRoundup() == null || item.getRoundup().getCompletedAt() == null)
                            .forEach(item -> item.setFollowupEligible(true));
                }
            } else {
                batch.setFollowupSentAt(acknowledgedAt);
            }
            if (decision.isCloseAfterSend()) {
                closeBatch(batch, acknowledgedAt, EmailDeliveryCloseReason.COMPLETE);
            }
            batchRepository.save(batch);
            log.info("Email delivery acknowledged batchId={} part={} itemCount={}", batch.getId(), part,
                    decision.getItems().size());
        });
    }

    private void associateRoundups(EmailDeliveryBatch batch) {
        List<Long> unresolvedConfigIds = batch.getItems().stream()
                .filter(item -> item.getRoundup() == null)
                .map(EmailDeliveryItem::getConfigId).collect(Collectors.toList());
        if (unresolvedConfigIds.isEmpty()) {
            return;
        }
        Map<Long, Roundup> roundups = emailRoundupRepository.findAllByDeliveryConfigIdInAndDate(
                        unresolvedConfigIds, Date.valueOf(batch.getDeliveryDate())).stream()
                .filter(roundup -> roundup.getCompletedAt() != null)
                .collect(Collectors.toMap(Roundup::getDeliveryConfigId, Function.identity(), (left, right) -> left));
        batch.getItems().stream().filter(item -> item.getRoundup() == null)
                .forEach(item -> item.setRoundup(roundups.get(item.getConfigId())));
    }

    private <T> List<T> collectPages(Function<Pageable, Page<T>> pageLoader) {
        List<T> values = new ArrayList<>();
        int pageNumber = 0;
        Page<T> page;
        do {
            page = pageLoader.apply(PageRequest.of(pageNumber, pageSize));
            if (page == null) {
                break;
            }
            values.addAll(page.getContent());
            pageNumber++;
        } while (page.hasNext());
        return values;
    }

    private void closeBatch(EmailDeliveryBatch batch, Instant closedAt, EmailDeliveryCloseReason reason) {
        batch.setClosedAt(closedAt);
        batch.setCloseReason(reason);
        batchRepository.save(batch);
    }

    private TransactionTemplate newTransaction() {
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);
        transaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        transaction.setTimeout(transactionTimeoutSeconds);
        return transaction;
    }

    static class EmailDeliveryException extends RuntimeException {
        EmailDeliveryException(String message, Throwable cause) {
            super(message, cause);
        }
    }
}