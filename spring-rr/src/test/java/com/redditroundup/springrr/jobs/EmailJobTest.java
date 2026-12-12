package com.redditroundup.springrr.jobs;

import com.redditroundup.springrr.services.EmailDeliveryService;
import org.junit.jupiter.api.Test;

import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;

class EmailJobTest {
    @Test
    void scheduledJobDelegatesToDeliveryCoordinator() {
        EmailDeliveryService service = mock(EmailDeliveryService.class);

        new EmailJob(service).scheduledSendMail();

        verify(service).runScheduledPoll();
    }
}