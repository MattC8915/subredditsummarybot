package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import com.redditroundup.springrr.services.EmailService;
import com.redditroundup.springrr.services.FlaskService;
import com.redditroundup.springrr.services.JsonService;
import com.redditroundup.springrr.services.UserConfigService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.cache.CacheManager;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.stereotype.Controller;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;

import java.io.IOException;
import java.util.List;


/**
 * Called when a user clicks on a verification link in their email
 */
@Controller
public class EmailVerificationController extends NavController{
    Logger logger = LoggerFactory.getLogger(EmailVerificationController.class);

    @Autowired
    ConfirmationCodeRepository confirmationCodeRepository;

    @Autowired
    EmailAccountRepository emailAccountRepository;

    @Autowired
    FlaskService flaskService;

    @Autowired
    UserConfigService userConfigService;

    @Autowired
    private EmailService emailService;
    @Autowired
    private ConfigRepository configRepository;
    @Autowired
    private RedditAccountRepository redditAccountRepository;

    public EmailVerificationController(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
    }

    @GetMapping("/confirm/{code}")
    public ModelAndView verifyEmailWithCode(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                              @PathVariable String code, RedirectAttributes attributes) {
        RRUser user = getUserFromPrincipal(principal);
        ConfirmationCode confirmationCode = confirmationCodeRepository.findByCodeAndUser(code, user);
        if (confirmationCode == null) {
            attributes.addAttribute("toast", "emailfailure");
            logger.error(String.format("Invalid code [%s] for user [%s]", code, user.getId().toString()));
            return navToCorrectLocation(principal, attributes, null, true);
        }
        // Create new verified account row for this email and user
        String email = confirmationCode.getEmail();
        EmailAccount emailAccount = user.getEmailAccount();

        if (emailAccount == null) {
            logger.error(String.format("Email account is null for user [%s]", user.getId().toString()));
            // something bad happened
            attributes.addAttribute("toast", "emailfailure");
        } else {
            // Success!
            emailAccount.setVerified(true);
            emailAccountRepository.saveAndFlush(emailAccount);
            rrUserRepository.saveAndFlush(user);
            // now delete all confirmation codes for this email
            List<ConfirmationCode> codes = confirmationCodeRepository.findAllByEmail(email);
            confirmationCodeRepository.deleteAll(codes);
            logger.info(String.format("Successfully confirmed email [%s] for user [%s]", emailAccount.getUsername(), user.getId().toString()));
            attributes.addAttribute("toast", "emailsuccess");
        }
        return navToCorrectLocation(principal, attributes, null, true);
    }

    @PutMapping("/api/sendConfirmation/")
    @ResponseBody
    @Transactional
    public ResponseEntity<String> sendConfirmationEmail(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal) throws IOException {
        RRUser user = getUserFromPrincipal(principal);
        DeliveryAccount emailAccount = user.getEmailAccount();
        if (emailAccount == null) {
            logger.error(String.format("Can not send confirmation, email doesn't exist for user [%d]", user.getId()));
            return errorJsonResponse("email-not-found", null);
        } else {
            emailService.sendConfirmation(user, emailAccount.getUsername());
            return successJsonResponse();
        }
    }

    @Transactional
    @PutMapping("/api/email/")
    public ResponseEntity<String> saveEmail(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                            @RequestBody EmailRequest emailRequest, RedirectAttributes attributes) {
        RRUser user = getUserFromPrincipal(principal);
        String newEmailAddress = emailRequest.getEmail();
        DeliveryAccount existingAccount = user.getDeliveryAccount();

        // delete existing account and create new one
        EmailAccount newDeliveryAccount = (EmailAccount)
                userConfigService.changeDeliveryAccount(user, emailRequest.getEmail(), DeliveryMethod.EMAIL);

        if (newDeliveryAccount == null) {
            // this account is already in use by another user
            return errorJsonResponse("used-email", null);
        }

        // determine if this new email is already verified
        boolean shouldSendConfirmation = true;
        if (existingAccount != null && existingAccount.getUsername().toLowerCase().equals(
                newDeliveryAccount.getUsername().toLowerCase())) {
            logger.info(String.format("The user [%d] didn't actually change their email..", user.getId()));
            // they didn't actually change the email
            newDeliveryAccount.setVerified(existingAccount.getVerified());
            shouldSendConfirmation = !existingAccount.getVerified();
        }
        // send a confirmation email
        if (shouldSendConfirmation) {
            emailService.sendConfirmation(user, newEmailAddress);
        }
        // save
        user.setEmailAccount(newDeliveryAccount);
        emailAccountRepository.saveAndFlush(newDeliveryAccount);
        rrUserRepository.save(user);

        return successJsonResponse();
    }
}