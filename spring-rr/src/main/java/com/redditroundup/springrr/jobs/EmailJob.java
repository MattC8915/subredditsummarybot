package com.redditroundup.springrr.jobs;

import com.redditroundup.springrr.services.EmailDeliveryService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(
        prefix = "email.delivery.scheduler",
        name = "enabled",
        havingValue = "true",
        matchIfMissing = false
)
public class EmailJob {
    private static final Logger log = LoggerFactory.getLogger(EmailJob.class);
    private final EmailDeliveryService emailDeliveryService;

    @Autowired
    public EmailJob(EmailDeliveryService emailDeliveryService) {
        this.emailDeliveryService = emailDeliveryService;
    }

    // every 30 mins
    @Scheduled(fixedRate = 1000 * 60 * 30)
//    @Scheduled(fixedRate = 1000 * 60 * 5)
//    @Scheduled(fixedRate = 1000)
    public void scheduledSendMail() {
        log.info("Running scheduled email delivery poll");
        emailDeliveryService.runScheduledPoll();
    }
}