package com.redditroundup.springrr.services;

import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.model.entity.*;
import com.redditroundup.springrr.model.repository.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.List;

@Service
public class UserConfigService {
    Logger logger = LoggerFactory.getLogger(UserConfigService.class);

    @Autowired
    CategoryRepository categoryRepository;

    @Autowired
    ConfigRepository configRepository;

    @Autowired
    RedditAccountRepository redditAccountRepository;

    @Autowired
    EmailAccountRepository emailAccountRepository;
    @Autowired
    private RoundupRepository roundupRepository;

    DeliveryAccount checkIfUsernameExists(String username, boolean isEmail){
        if (isEmail) {
            return emailAccountRepository.findByUsernameIgnoreCase(username);
        } else {
            return redditAccountRepository.findByUsernameIgnoreCase(username);
        }
    }

    void deleteAccount(DeliveryAccount deliveryAccount, boolean isEmail) {
        if (isEmail) {
            EmailAccount emailAccount = (EmailAccount) deliveryAccount;
            emailAccount = emailAccountRepository.save(emailAccount);
            emailAccountRepository.delete(emailAccount);
        } else {
            RedditAccount redditAccount = (RedditAccount) deliveryAccount;
            redditAccount.setSubscribedTo(new ArrayList<>());
            redditAccount = redditAccountRepository.save(redditAccount);
            redditAccountRepository.delete(redditAccount);
        }
    }

    @Transactional
    public DeliveryAccount changeDeliveryAccount(RRUser user, String username, DeliveryMethod deliveryMethod) {
        logger.info(String.format("Changing delivery account for [%d] [%s], new username: [%s]",
                user.getId(), deliveryMethod.toString(), username));

        boolean isEmail = deliveryMethod.equals(DeliveryMethod.EMAIL);
        DeliveryAccount existingAccount = isEmail ? user.getEmailAccount() : user.getRedditAccount();
        // delete the user's current account
        if (existingAccount != null){
            logger.info(String.format("Deleting existing account: [%s]", existingAccount.getUsername()));
            existingAccount.setUser(null);
            if (isEmail){
                user.setEmailAccount(null);
            } else {
                user.setRedditAccount(null);
            }
            deleteAccount(existingAccount, isEmail);
        }

        // check if this account is used by someone else
        DeliveryAccount deliveryAccount = checkIfUsernameExists(username, isEmail);
        if (deliveryAccount != null && deliveryAccount.getUser() != null && !user.equals(deliveryAccount.getUser())) {
            // someone is already using this reddit account
            logger.error(String.format("This account is already in use by [%d]", deliveryAccount.getUser().getId()));
            return null;
        } else if (deliveryAccount == null) {
            deliveryAccount = isEmail ? new EmailAccount(user, username) : new RedditAccount(user, username);
        } else {
            //else for some reason it already exists in the db
        }

        updateConfigUsername(user, deliveryAccount, existingAccount);

        // attach the two entities
        deliveryAccount.setUser(user);
        return deliveryAccount;
    }

    /**
     * After a user changes their delivery account we need to update the configs and categories that reference
     * the given account type
     * TODO refactor user_config so it has a reference to delivery_account id
     */
    @Transactional
    public void updateConfigUsername(RRUser user, DeliveryAccount newAccount, DeliveryAccount existingAccount) {
        logger.info("New account [{}], old account [{}]",
                newAccount == null ? "null" : newAccount.getUsername(),
                existingAccount == null ? "null" : existingAccount.getUsername());

        if (newAccount == null) {
            logger.info("New account is null, not doing this");
            return;
        }
        if (existingAccount == null) {
            logger.info("Existing account is null, not doing this");
            return;
        }
        if (user.getDeliveryMethod().equals(newAccount.getDeliveryMethod().name())) {
            logger.info("User still has old deliverymethod, not doing this");
            return;
        }
        // update this user's configs to use the new username TODO refactor, this shouldn't be necessary
        List<Roundup> roundups = roundupRepository.findByUsername(existingAccount.getUsername());
        List<Config> configs = configRepository.findByUser(user);
        logger.info(String.format("Changing username to [%s] for %d user configs and [%d] roundups",
                newAccount, configs.size(), roundups.size()));
        for(Config uc : configs) {
            uc.setUsername(newAccount.getUsername());
        }
        for(Roundup r : roundups) {
            r.setUsername(newAccount.getUsername());
        }
        roundupRepository.saveAll(roundups);
        roundupRepository.flush();
        configRepository.saveAll(configs);
        configRepository.flush();
    }
}