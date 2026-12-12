package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.EmailDeliveryPart;
import com.redditroundup.springrr.enums.MailFrequency;
import com.redditroundup.springrr.model.entity.Roundup;
import com.redditroundup.springrr.model.repository.ConfirmationCodeRepository;
import org.junit.jupiter.api.Test;
import org.springframework.mail.javamail.JavaMailSender;
import org.springframework.test.util.ReflectionTestUtils;

import javax.mail.Session;
import javax.mail.internet.MimeMessage;
import java.time.LocalDate;
import java.util.Collections;
import java.util.Properties;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;

class EmailServiceTest {
    @Test
    void confirmationNamesConfiguredSiteAndUsesItsLink() {
        String previousBaseUrl = com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;
        try {
            new com.redditroundup.springrr.enums.Constants()
                    .setBaseUrl("https://roundups.example.invalid/fork");
            JavaMailSender sender = mock(JavaMailSender.class);
            EmailService service = new EmailService();
            ReflectionTestUtils.setField(service, "emailSender", sender);
            ReflectionTestUtils.setField(service, "mailFrom", "noreply@example.invalid");
            ReflectionTestUtils.setField(service, "confirmationCodeRepository",
                    mock(ConfirmationCodeRepository.class));
            com.redditroundup.springrr.model.entity.RRUser user =
                    new com.redditroundup.springrr.model.entity.RRUser();
            user.setUsername("example_reader");

            service.sendConfirmation(user, "reader@example.invalid");

            org.mockito.ArgumentCaptor<org.springframework.mail.SimpleMailMessage> message =
                    org.mockito.ArgumentCaptor.forClass(org.springframework.mail.SimpleMailMessage.class);
            verify(sender).send(message.capture());
            assertThat(message.getValue().getText())
                    .contains("contact email on https://roundups.example.invalid/fork.")
                    .contains("https://roundups.example.invalid/fork/confirm/");
        } finally {
            new com.redditroundup.springrr.enums.Constants().setBaseUrl(previousBaseUrl);
        }
    }

    @Test
    void followupSubjectUsesOriginalDeliveryDate() throws Exception {
        JavaMailSender sender = mock(JavaMailSender.class);
        MimeMessage message = new MimeMessage(Session.getInstance(new Properties()));
        when(sender.createMimeMessage()).thenReturn(message);
        EmailService service = new EmailService();
        ReflectionTestUtils.setField(service, "emailSender", sender);
        ReflectionTestUtils.setField(service, "mailFrom", "noreply@example.invalid");
        ReflectionTestUtils.setField(service, "confirmationCodeRepository",
                mock(ConfirmationCodeRepository.class));
        Roundup roundup = new Roundup();
        roundup.setId(4L);
        roundup.setSubreddit("python");
        roundup.setFrequency(MailFrequency.weekly);

        service.sendRoundupMessage("reader@example.com", Collections.singletonList(roundup),
                LocalDate.of(2026, 7, 19), EmailDeliveryPart.FOLLOW_UP);

        assertThat(message.getSubject())
                .isEqualTo("Additional roundups are ready. Sunday, July 19, 2026");
        verify(sender).send(message);
    }
}