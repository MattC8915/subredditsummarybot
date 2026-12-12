package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.ConfirmationCodeRepository;
import com.redditroundup.springrr.model.repository.EmailAccountRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.mail.SimpleMailMessage;
import org.springframework.mail.javamail.JavaMailSender;
import org.springframework.mail.javamail.MimeMailMessage;
import org.springframework.mail.javamail.MimeMessageHelper;
import org.springframework.stereotype.Component;
import org.springframework.stereotype.Service;

import javax.mail.MessagingException;
import javax.mail.internet.MimeMessage;
import javax.transaction.Transactional;
import java.io.IOException;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.stream.Collectors;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import com.redditroundup.springrr.enums.EmailDeliveryPart;
import org.owasp.encoder.Encode;

import static com.redditroundup.springrr.enums.Constants.R4R_BASE_URL;


@Service
@Component
public class EmailService {

    @Autowired
    private JavaMailSender emailSender;

    @Autowired
    private ConfirmationCodeRepository confirmationCodeRepository;

    @Value("${mail.from}")
    private String mailFrom;

    private Logger logger = LoggerFactory.getLogger(EmailService.class);


    @Transactional
    public void sendRoundupMessage(String email, List<Roundup> roundups) throws MessagingException {
        sendRoundupMessage(email, roundups, LocalDate.now(), EmailDeliveryPart.MAIN);
    }

    public void sendRoundupMessage(String email, List<Roundup> roundups, LocalDate deliveryDate,
                                   EmailDeliveryPart deliveryPart) throws MessagingException {
        String stringDate = deliveryDate.format(DateTimeFormatter.ofPattern("EEEE, MMMM dd, yyyy"));

        StringBuilder html = new StringBuilder("<html><body>");
        roundups = roundups.stream().sorted(Comparator.comparing(Roundup::getSubreddit))
                .collect(Collectors.toList());
        for (Roundup roundup : roundups) {
            html.append(String.format("<br/><a href='%s'>%s %s</a>",
                    Encode.forHtmlAttribute(roundup.getUrl()), Encode.forHtmlContent(roundup.getSubreddit()),
                    Encode.forHtmlContent(String.valueOf(roundup.getFrequency()))));
        }
        html.append("</body></html>");

        String prefix = deliveryPart == EmailDeliveryPart.FOLLOW_UP
                ? "Additional roundups are ready. " : "Your roundups are ready. ";
        sendHtmlMessage(email, prefix + stringDate, html.toString());
    }

    public void sendHtmlMessage(String to, String subject, String html) throws MessagingException {
        logger.info("Sending html email");
        MimeMessage mimeMessage = emailSender.createMimeMessage();
        MimeMessageHelper helper = new MimeMessageHelper(mimeMessage, "utf-8");
        helper.setText(html, true);
        helper.setTo(to);
        helper.setSubject(subject);
        helper.setFrom(mailFrom);
        emailSender.send(mimeMessage);
    }
    public void sendSimpleMessage(String to, String subject, String text) {
        logger.info("Sending simple email");
        SimpleMailMessage message = new SimpleMailMessage();
        message.setFrom(mailFrom);
        message.setTo(to);
        message.setSubject(subject);
        message.setText(text);
        emailSender.send(message);
    }
    public String generateRandomCode() {
        int leftLimit = 48; // numeral '0'
        int rightLimit = 122; // letter 'z'
        int targetStringLength = 10;
        Random random = new Random();

        return random.ints(leftLimit, rightLimit + 1)
                .filter(i -> (i <= 57 || i >= 65) && (i <= 90 || i >= 97))
                .limit(targetStringLength)
                .collect(StringBuilder::new, StringBuilder::appendCodePoint, StringBuilder::append)
                .toString();
    }

    public void sendConfirmation(RRUser user, String newEmailAddress) {
        ConfirmationCode code = new ConfirmationCode(user, generateRandomCode(), newEmailAddress, new Date());
        confirmationCodeRepository.save(code);
        logger.info("Sending confirmation email");
        String url = R4R_BASE_URL + "/confirm/" + code.getCode();
        String msg = String.format("Hello %s,\nThis email address was recently entered as your contact email on " +
                "%s. If you did not do this, you can ignore this message. Otherwise please " +
                "verify your email address by clicking on the following link: %s\n" +
                "This link will expire after 24 hours.", user.getUsername(), R4R_BASE_URL, url);
        sendSimpleMessage(newEmailAddress, "Verify your email for subreddit roundups", msg);
    }
}