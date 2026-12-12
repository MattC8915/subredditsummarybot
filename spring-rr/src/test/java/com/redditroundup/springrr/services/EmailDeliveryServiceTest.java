package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.EmailDeliveryPart;
import com.redditroundup.springrr.enums.EmailDeliveryCloseReason;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.batch.support.transaction.ResourcelessTransactionManager;
import org.springframework.data.domain.PageImpl;
import org.springframework.data.domain.Pageable;

import javax.mail.MessagingException;
import javax.persistence.EntityManager;
import java.time.*;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class EmailDeliveryServiceTest {
    private EmailDeliveryBatchRepository batchRepository;
    private ConfigRepository configRepository;
    private RRUserRepository userRepository;
    private EmailRoundupRepository emailRoundupRepository;
    private EmailService emailService;
    private EntityManager entityManager;
    private EmailDeliveryService service;

    @BeforeEach
    void setUp() {
        batchRepository = mock(EmailDeliveryBatchRepository.class);
        configRepository = mock(ConfigRepository.class);
        userRepository = mock(RRUserRepository.class);
        emailRoundupRepository = mock(EmailRoundupRepository.class);
        emailService = mock(EmailService.class);
        entityManager = mock(EntityManager.class);
        Clock clock = Clock.fixed(Instant.parse("2026-07-19T19:00:00Z"),
                ZoneId.of("America/New_York"));
        service = new EmailDeliveryService(batchRepository, configRepository,
                userRepository, emailRoundupRepository, emailService, new EmailDeliveryPolicy(),
                new ResourcelessTransactionManager(), entityManager, clock, true,
                "2026-07-19", 100, 90, "vps");
    }

    @Test
    void acknowledgedMainMarksItemsAndClosesCompleteBatch() throws Exception {
        RRUser user = verifiedEmailUser();
        EmailDeliveryBatch batch = readyBatch(user);
        when(batchRepository.findById(8L)).thenReturn(Optional.of(batch));
        when(userRepository.findLockedById(7L)).thenReturn(Optional.of(user));
        when(batchRepository.findLockedWithItemsById(8L)).thenReturn(Optional.of(batch));

        service.processBatch(8L);

        EmailDeliveryItem item = batch.getItems().get(0);
        assertThat(batch.getMainSentAt()).isNotNull();
        assertThat(batch.getClosedAt()).isNotNull();
        assertThat(batch.getCloseReason()).isEqualTo(EmailDeliveryCloseReason.COMPLETE);
        assertThat(item.getDeliveredPart()).isEqualTo(EmailDeliveryPart.MAIN);
        verify(emailService).sendRoundupMessage(eq("reader@example.com"), anyList(),
                eq(LocalDate.of(2026, 7, 19)), eq(EmailDeliveryPart.MAIN));
    }

    @Test
    void smtpFailureLeavesAcknowledgementFieldsUnset() throws Exception {
        RRUser user = verifiedEmailUser();
        EmailDeliveryBatch batch = readyBatch(user);
        when(batchRepository.findById(8L)).thenReturn(Optional.of(batch));
        when(userRepository.findLockedById(7L)).thenReturn(Optional.of(user));
        when(batchRepository.findLockedWithItemsById(8L)).thenReturn(Optional.of(batch));
        doThrow(new MessagingException("temporary failure")).when(emailService)
                .sendRoundupMessage(anyString(), anyList(), any(LocalDate.class), any(EmailDeliveryPart.class));

        assertThatThrownBy(() -> service.processBatch(8L))
                .isInstanceOf(EmailDeliveryService.EmailDeliveryException.class);

        assertThat(batch.getMainSentAt()).isNull();
        assertThat(batch.getItems().get(0).getDeliveredPart()).isNull();
        verify(batchRepository, never()).save(argThat(saved -> saved.getMainSentAt() != null));
    }

    @Test
    void revokedConsentClosesWithoutSmtp() {
        RRUser user = verifiedEmailUser();
        user.setDeliveryMethod("REDDIT");
        EmailDeliveryBatch batch = readyBatch(user);
        when(batchRepository.findById(8L)).thenReturn(Optional.of(batch));
        when(userRepository.findLockedById(7L)).thenReturn(Optional.of(user));
        when(batchRepository.findLockedWithItemsById(8L)).thenReturn(Optional.of(batch));

        service.processBatch(8L);

        assertThat(batch.getCloseReason()).isEqualTo(EmailDeliveryCloseReason.CONSENT_REVOKED);
        verifyNoInteractions(emailService);
    }

    @Test
    void nonProductionPollCreatesNoLedgerStateAndSendsNothing() {
        Clock clock = Clock.fixed(Instant.parse("2026-07-19T19:00:00Z"),
                ZoneId.of("America/New_York"));
        EmailDeliveryService nonProduction = new EmailDeliveryService(batchRepository,
                configRepository, userRepository, emailRoundupRepository, emailService,
                new EmailDeliveryPolicy(), new ResourcelessTransactionManager(), entityManager,
                clock, true, "2026-07-19", 100, 90, "mac");

        nonProduction.runScheduledPoll();

        verifyNoInteractions(batchRepository, configRepository, userRepository,
                emailService, entityManager);
    }

    @Test
    void pollSnapshotsOnlyTodayAndRecoversExistingYesterdayBatches() {
        Clock clock = Clock.fixed(Instant.parse("2026-07-19T19:00:00Z"),
                ZoneId.of("America/New_York"));
        EmailDeliveryService pagedService = spy(new EmailDeliveryService(batchRepository,
                configRepository, userRepository, emailRoundupRepository, emailService,
                new EmailDeliveryPolicy(), new ResourcelessTransactionManager(), entityManager,
                clock, true, "2026-07-18", 1, 90, "vps"));
        RRUser first = verifiedEmailUser();
        first.setId(1L);
        RRUser second = verifiedEmailUser();
        second.setId(2L);
        when(userRepository.findAllByDeliveryMethodOrderByIdAsc(eq("EMAIL"), any(Pageable.class)))
                .thenAnswer(invocation -> page(invocation.getArgument(1), Arrays.asList(first, second)));
        when(batchRepository.findOpenIdsBetween(eq(LocalDate.of(2026, 7, 18)),
                eq(LocalDate.of(2026, 7, 19)), any(Pageable.class)))
                .thenAnswer(invocation -> page(invocation.getArgument(2), Arrays.asList(18L, 19L)));
        when(batchRepository.findOldOpenIds(eq(LocalDate.of(2026, 7, 18)), any(Pageable.class)))
                .thenAnswer(invocation -> page(invocation.getArgument(1), Arrays.asList(16L, 17L)));
        when(batchRepository.findClosedIdsBefore(any(Instant.class), any(Pageable.class)))
                .thenReturn(Collections.singletonList(99L));
        List<String> events = new ArrayList<>();
        doAnswer(invocation -> {
            events.add("snapshot:" + invocation.getArgument(1) + ":" + invocation.getArgument(0));
            return 100L;
        }).when(pagedService).createSnapshot(anyLong(), any(LocalDate.class));
        doAnswer(invocation -> {
            events.add("process:" + invocation.getArgument(0));
            return null;
        }).when(pagedService).processBatch(anyLong());

        pagedService.runScheduledPoll();

        assertThat(events).containsExactly(
                "snapshot:2026-07-19:1", "snapshot:2026-07-19:2",
                "process:18", "process:19", "process:16", "process:17");
        verify(userRepository).findAllByDeliveryMethodOrderByIdAsc(eq("EMAIL"),
                argThat(pageable -> pageable.getPageNumber() == 1));
        verify(batchRepository).findOpenIdsBetween(any(LocalDate.class), any(LocalDate.class),
                argThat(pageable -> pageable.getPageNumber() == 1));
        verify(batchRepository).findOldOpenIds(any(LocalDate.class),
                argThat(pageable -> pageable.getPageNumber() == 1));
        verify(batchRepository).deleteAllByIdInBatch(Collections.singletonList(99L));
    }

    @Test
    void batchBeforeActivationIsExpiredWithoutRoundupLookupOrSmtp() {
        Clock clock = Clock.fixed(Instant.parse("2026-07-20T12:00:00Z"),
                ZoneId.of("America/New_York"));
        EmailDeliveryService activatedService = new EmailDeliveryService(batchRepository,
                configRepository, userRepository, emailRoundupRepository, emailService,
                new EmailDeliveryPolicy(), new ResourcelessTransactionManager(), entityManager,
                clock, true, "2026-07-20", 100, 90, "vps");
        RRUser user = verifiedEmailUser();
        EmailDeliveryBatch batch = missingBatch(user);
        when(batchRepository.findById(8L)).thenReturn(Optional.of(batch));
        when(userRepository.findLockedById(7L)).thenReturn(Optional.of(user));
        when(batchRepository.findLockedWithItemsById(8L)).thenReturn(Optional.of(batch));

        activatedService.processBatch(8L);

        assertThat(batch.getCloseReason()).isEqualTo(EmailDeliveryCloseReason.EXPIRED);
        verifyNoInteractions(emailRoundupRepository, emailService);
    }

    @Test
    void repeatedUncachedLookupObservesNewlyCompletedRoundup() throws Exception {
        RRUser user = verifiedEmailUser();
        EmailDeliveryBatch batch = missingBatch(user);
        Roundup roundup = readyRoundup();
        roundup.setDeliveryConfigId(42L);
        when(batchRepository.findById(8L)).thenReturn(Optional.of(batch));
        when(userRepository.findLockedById(7L)).thenReturn(Optional.of(user));
        when(batchRepository.findLockedWithItemsById(8L)).thenReturn(Optional.of(batch));
        when(emailRoundupRepository.findAllByDeliveryConfigIdInAndDate(anyCollection(), any(java.sql.Date.class)))
                .thenReturn(Collections.emptyList(), Collections.singletonList(roundup));

        service.processBatch(8L);
        service.processBatch(8L);

        verify(emailRoundupRepository, times(2))
                .findAllByDeliveryConfigIdInAndDate(anyCollection(), any(java.sql.Date.class));
        verify(emailService).sendRoundupMessage(eq("reader@example.com"), anyList(),
                eq(LocalDate.of(2026, 7, 19)), eq(EmailDeliveryPart.MAIN));
    }

    private <T> PageImpl<T> page(Pageable pageable, List<T> values) {
        int index = pageable.getPageNumber();
        List<T> content = index < values.size()
                ? Collections.singletonList(values.get(index)) : Collections.emptyList();
        return new PageImpl<>(content, pageable, values.size());
    }

    private RRUser verifiedEmailUser() {
        RRUser user = new RRUser();
        user.setId(7L);
        user.setEnabled(true);
        user.setDeliveryMethod("EMAIL");
        EmailAccount account = new EmailAccount(user, "reader@example.com");
        account.setVerified(true);
        user.setEmailAccount(account);
        return user;
    }

    private EmailDeliveryBatch readyBatch(RRUser user) {
        Roundup roundup = readyRoundup();
        EmailDeliveryItem item = new EmailDeliveryItem();
        item.setConfigId(42L);
        item.setRoundup(roundup);
        EmailDeliveryBatch batch = new EmailDeliveryBatch();
        batch.setId(8L);
        batch.setUser(user);
        batch.setDeliveryDate(LocalDate.of(2026, 7, 19));
        batch.addItem(item);
        return batch;
    }

    private EmailDeliveryBatch missingBatch(RRUser user) {
        EmailDeliveryItem item = new EmailDeliveryItem();
        item.setConfigId(42L);
        EmailDeliveryBatch batch = new EmailDeliveryBatch();
        batch.setId(8L);
        batch.setUser(user);
        batch.setDeliveryDate(LocalDate.of(2026, 7, 19));
        batch.addItem(item);
        return batch;
    }

    private Roundup readyRoundup() {
        Roundup roundup = new Roundup();
        roundup.setId(99L);
        roundup.setSubreddit("python");
        roundup.setCompletedAt(Instant.parse("2026-07-19T18:00:00Z"));
        roundup.setRoundupPosts(new HashSet<>(Collections.singletonList(new RoundupPost())));
        return roundup;
    }
}