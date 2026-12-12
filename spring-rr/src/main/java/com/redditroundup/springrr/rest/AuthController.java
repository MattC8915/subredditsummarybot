package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.async.AsyncImportSubs;
import com.redditroundup.springrr.auth.MyUserDetails;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.enums.EntityProvider;
import com.redditroundup.springrr.model.entity.DeliveryAccount;
import com.redditroundup.springrr.model.entity.PasswordResetCode;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.repository.PasswordResetCodeRepository;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import com.redditroundup.springrr.model.repository.RoundupRepository;
import com.redditroundup.springrr.services.EmailService;
import com.redditroundup.springrr.services.FlaskService;
import com.redditroundup.springrr.services.HttpService;
import com.redditroundup.springrr.services.JsonService;
import org.codehaus.jettison.json.JSONException;
import org.codehaus.jettison.json.JSONObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cache.CacheManager;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.authentication.AuthenticationManager;
import org.springframework.security.authentication.InternalAuthenticationServiceException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.AuthenticationException;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.core.context.SecurityContext;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.web.bind.annotation.*;

import javax.servlet.http.Cookie;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.Date;
import java.util.List;

import static com.redditroundup.springrr.enums.Constants.*;

@RestController
public class AuthController extends NavController {

    private final EmailService emailService;
    Logger logger = LoggerFactory.getLogger(AuthController.class);

    FlaskService flaskService;
    RoundupRepository roundupRepository;
    PasswordResetCodeRepository passwordResetCodeRepository;
    AuthenticationManager authenticationManager;
    PasswordEncoder passwordEncoder;
    RRUserRepository rrUserRepository;
    AsyncImportSubs asyncImportSubs;
    HttpService httpService;
    CacheManager cacheManager;
    @Value(value="${captcha.secret}")
    String captchaSecret;

    public AuthController(JsonService jsonService, FlaskService flaskService,
                          PasswordResetCodeRepository passwordResetCodeRepository,
                          AuthenticationManager authenticationManager, PasswordEncoder passwordEncoder,
                          RRUserRepository rrUserRepository, RoundupRepository roundupRepository,
                          AsyncImportSubs asyncImportSubs, HttpService httpService, CacheManager cacheManager,
                          @Qualifier("emailService") EmailService emailService) {
        super(rrUserRepository, jsonService, cacheManager);
        this.flaskService = flaskService;
        this.passwordResetCodeRepository = passwordResetCodeRepository;
        this.authenticationManager = authenticationManager;
        this.passwordEncoder = passwordEncoder;
        this.rrUserRepository = rrUserRepository;
        this.roundupRepository = roundupRepository;
        this.asyncImportSubs = asyncImportSubs;
        this.httpService = httpService;
        this.emailService = emailService;
    }

    public ResponseEntity<String> logout(HttpServletResponse response, HttpServletRequest request) {
        request.getSession().invalidate();
        Cookie authC = new Cookie("auth", "false");
        authC.setMaxAge(0);
        authC.setPath("/");
        response.addCookie(authC);
        return successJsonResponse("true");
    }
    @PostMapping("/logout")
    public ResponseEntity<String> logoutPost(HttpServletResponse response, HttpServletRequest request) {
        return logout(response, request);
    }

    @GetMapping("/logout")
    public ResponseEntity<String> logoutGet(HttpServletResponse response, HttpServletRequest request) {
        return logout(response, request);
    }

    private ResponseEntity<String> lookForSignupErrors(SignupObject signupObject) {
        if (signupObject.getUsername().length() < MIN_USERNAME_LENGTH) {
            return errorJsonResponse("username-small", null);
        }
        if (signupObject.getUsername().length() > MAX_USERNAME_LENGTH) {
            return errorJsonResponse("username-large", null);
        }
        if (signupObject.getPassword().length() > MAX_PASSWORD_LENGTH) {
            return errorJsonResponse("password-large", null);
        }
        if (signupObject.getPassword().length() < MIN_PASSWORD_LENGTH) {
            return errorJsonResponse("password-small", null);
        }
        return null;
    }

    @PostMapping("/signup")
    public ResponseEntity<String> signup(HttpServletResponse response, HttpServletRequest request,
                                         @RequestBody SignupObject signupObject)
            throws JSONException, IOException, InterruptedException {

        ResponseEntity<String> signupError = lookForSignupErrors(signupObject);
        if (signupError != null) {
            return signupError;
        }

        RRUser existingUser = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.REDDIT_ROUNDUP, signupObject.getUsername());
        if (existingUser != null) {
            return errorJsonResponse("username-taken", null);
        }
        RRUser user = new RRUser(passwordEncoder.encode(signupObject.getPassword()),
                signupObject.getUsername(), EntityProvider.REDDIT_ROUNDUP, signupObject.getUsername(), false, new Date(), "REDDIT");
        user.setDeliveryMethod(DeliveryMethod.REDDIT.toString());
        user = rrUserRepository.saveAndFlush(user);
        logger.debug("Signup success");
        if (signupObject.getRoundupSignup() != null) {
            long roundupId = Long.parseLong(signupObject.getRoundupSignup());
            asyncImportSubs.asyncCopyConfig(roundupId, user);
        }
        return performLogin(user, signupObject, response);
    }


    @PostMapping("/login")
    public ResponseEntity<String> login(HttpServletResponse response, @RequestBody SignupObject signupObject)
            throws InterruptedException, JSONException, IOException {

        logger.info("Login attempt: {}", signupObject);
        RRUser user = rrUserRepository.findByProviderAndProviderUniqueId(
                EntityProvider.REDDIT_ROUNDUP, signupObject.getUsername());
        if (user == null) {
            logger.debug("Login failed, user doesn't exist");
            // pause for half a second (random int from 500-700), that's how long it takes to try and fail the authenticate() method.
            int sleepTime = (int) (Math.random() * 200) + 500;
            Thread.sleep(sleepTime);
            return errorJsonResponse("error", HttpStatus.UNAUTHORIZED);
        } else if (signupObject.getRoundupSignup() != null) {
            long roundupId = Long.parseLong(signupObject.getRoundupSignup());
            asyncImportSubs.asyncCopyConfig(roundupId, user);
        }
        return performLogin(user, signupObject, response);
    }

public ResponseEntity<String> performLogin(RRUser user, SignupObject signupObject, HttpServletResponse response) throws JSONException {
        MyUserDetails principal = new MyUserDetails(user);
        UsernamePasswordAuthenticationToken auth = new UsernamePasswordAuthenticationToken(principal, signupObject.getPassword(),
                principal.getAuthorities());
        Authentication authentication;
        try {
            authentication = authenticationManager.authenticate(auth);
        } catch (InternalAuthenticationServiceException e) {
            logger.debug("Login failed, wrong password");
            return errorJsonResponse("error", HttpStatus.UNAUTHORIZED);
        }
        SecurityContext context = SecurityContextHolder.createEmptyContext();
        context.setAuthentication(authentication);
        SecurityContextHolder.setContext(context);
        logger.debug("Login success");
        response.addCookie(new Cookie("captcha", "false"));
        JSONObject jsonResponse = new JSONObject();
        jsonResponse.put("success", user.getId().toString());

        if (signupObject.getRoundupSignup() != null) {
            jsonResponse.put("navTo", "/roundups/" + signupObject.getRoundupSignup());
        }
        Cookie authCookie = new Cookie("auth", String.valueOf(true));
        authCookie.setPath("/");
        authCookie.setMaxAge(10000);
        response.addCookie(authCookie);

        return successJsonResponse(jsonResponse);
    }

    @PostMapping("/deleteAccount")
    public ResponseEntity<String> deleteAccount(HttpServletRequest request,
                                                @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal)
            throws IOException {

        RRUser user = getUserFromPrincipal(principal);
        JSONObject resp = flaskService.deleteAccount(user.getId());
        try {
            if (resp.getBoolean("success")) {
                logger.info("Successfully deleted user:" + user.getId().toString());
                request.getSession().invalidate();
                return successJsonResponse();
            }
        } catch (JSONException e) {
            // ignore
        }

        logger.info("Error deleting user:" + user.getId().toString());
        return errorJsonResponse("Error deleting config", null);
    }

    @PostMapping("/password")
    public ResponseEntity<String> changePassword(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                 @RequestBody PasswordChange passwordChange) {
        if (passwordChange.getNewPassword().length() < MIN_PASSWORD_LENGTH) {
            logger.info("Password change failed, password too short");
            return errorJsonResponse("password-small", null);
        }
        if (passwordChange.getNewPassword().length() > MAX_PASSWORD_LENGTH) {
            logger.info("Password change failed, password too long");
            return errorJsonResponse("password-large", null);
        }
        RRUser user = getUserFromPrincipal(principal);

        // try authenticating with the 'old' password
        MyUserDetails userDetails = new MyUserDetails(user);
        UsernamePasswordAuthenticationToken auth = new UsernamePasswordAuthenticationToken(userDetails,
                passwordChange.getOldPassword(), userDetails.getAuthorities());
        try {
            authenticationManager.authenticate(auth);
        } catch (AuthenticationException e) {
            logger.info("Change password failed, could not authenticate");
            return errorJsonResponse("password-incorrect", HttpStatus.BAD_REQUEST);
        }

        // if no exceptions are thrown, set the new password
        user.setPassword(passwordEncoder.encode(passwordChange.getNewPassword()));
        rrUserRepository.saveAndFlush(user);
        logger.info("Change password succeeded");
        return successJsonResponse();
    }

    @PostMapping("/passwordReset/{code}")
    public ResponseEntity<String> passwordReset(@PathVariable(name="code") String code, @RequestBody SignupObject signupObject) {
        if (signupObject.getPassword().length() < MIN_PASSWORD_LENGTH) {
            logger.info("Password reset failed, password too short");
            return errorJsonResponse("bad-password", null);
        }
        if (signupObject.getPassword().length() > MAX_PASSWORD_LENGTH) {
            logger.info("Password reset failed, password too short");
            return errorJsonResponse("bad-password", null);
        }

        // get the user with the entered username
        RRUser user = rrUserRepository
                .findByProviderAndProviderUniqueId(EntityProvider.REDDIT_ROUNDUP, signupObject.getUsername());
        if (user == null) {
            logger.info("Password reset failed, username doesn't exist");
            return errorJsonResponse("error", null);
        }

        // get the code with the code and RRUser
        PasswordResetCode resetCode = passwordResetCodeRepository.findByCodeAndUser(code, user);
        if (resetCode == null) {
            logger.info("Password reset failed, invalid code or user");
            return errorJsonResponse("error", null);
        }
        else {
            // save the new password
            user.setPassword(passwordEncoder.encode(signupObject.getPassword()));
            rrUserRepository.saveAndFlush(user);

            // delete all reset codes for this user
            List<PasswordResetCode> userCodes = passwordResetCodeRepository.findAllByUser(user);
            passwordResetCodeRepository.deleteAll(userCodes);
            logger.info("Password reset succeeded");
            return successJsonResponse();
        }
    }

    @PostMapping("/forgotPassword")
    public ResponseEntity<String> forgotPassword(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
                                 @RequestBody ForgotPassword forgotPassword) throws IOException, JSONException {
        RRUser user = rrUserRepository.findByUsername(forgotPassword.getUsername());
        if (user == null) {
            logger.info("Forgot password failed, bad username");
            // user with this username doesn't exist
            return errorJsonResponse("no-contact", null);
        }
        if (!user.getProvider().equals(EntityProvider.REDDIT_ROUNDUP)) {
            logger.info("Forgot password failed, google or facebook user");
            // user's password is not managed by reddit roundup
            return errorJsonResponse("not-managed", null);
        }
        if (user.getDeliveryAccounts().size() == 0) {
            logger.info("Forgot password failed, no contact info");
            // user doesn't have any configured delivery
            return errorJsonResponse("no-contact", null);
        }
        DeliveryMethod deliveryMethod = forgotPassword.getDeliveryMethod();
        DeliveryAccount deliveryAccount;
        if (deliveryMethod.equals(DeliveryMethod.EMAIL)) {
            DeliveryAccount deliverOpt = user.getEmailAccount();
            if (deliverOpt != null && deliverOpt.getVerified()) {
                deliveryAccount = deliverOpt;
            } else {
                logger.info("Forgot password failed, no verified email");
                return errorJsonResponse("no-contact", null);
            }
            String code = emailService.generateRandomCode();
            String url = R4R_BASE_URL + "/passwordReset/" + code;
            String subject = "Roundup for Reddit password reset";
            String body = "You recently requested a password reset for Roundup for Reddit. Visit the following link to " +
                    "create a new password.\n\n" + url + "\n\nThis link will expire after 24 hours.";
            emailService.sendSimpleMessage(deliveryAccount.getUsername(), subject, body);
            return successJsonResponse();
        } else {
            DeliveryAccount deliverOpt = user.getRedditAccount();
            if (deliverOpt == null) {
                logger.info("Forgot password failed, no reddit");
                return errorJsonResponse("no-contact", null);
            }
            deliveryAccount = deliverOpt;
            JSONObject resp = flaskService.sendPasswordReset(user.getId(), deliveryMethod, deliveryAccount.getUsername());
            return successJsonResponse(resp);
        }
    }

    @PostMapping("/captcha")
    public ResponseEntity<String> verifyCaptcha(HttpServletResponse response,
                                                @RequestBody CaptchaRequest captchaRequest)
            throws IOException, JSONException {
        response.addCookie(new Cookie("captcha", "true"));
        String url = String.format("https://www.google.com/recaptcha/api/siteverify?secret=%s&response=%s",
                captchaSecret, captchaRequest.getResponseKey());
        JSONObject result = httpService.get(url, null);

        boolean success = result.getBoolean("success");
        if (!success) {
            logger.info("Captcha failure: " + result.toString());
        }
        return success ? successJsonResponse() : errorJsonResponse("error", HttpStatus.BAD_REQUEST);
    }

}