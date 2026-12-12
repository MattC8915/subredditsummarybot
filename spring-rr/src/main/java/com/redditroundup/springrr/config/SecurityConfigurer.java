package com.redditroundup.springrr.config;

import com.redditroundup.springrr.auth.MyUserDetailsService;
import com.redditroundup.springrr.enums.EntityProvider;
import com.redditroundup.springrr.model.entity.EmailAccount;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.repository.EmailAccountRepository;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.core.env.Environment;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.security.authentication.AuthenticationManager;
import org.springframework.security.config.BeanIds;
import org.springframework.security.config.annotation.authentication.builders.AuthenticationManagerBuilder;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.builders.WebSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.annotation.web.configuration.WebSecurityConfigurerAdapter;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.AuthenticationException;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.oauth2.client.authentication.OAuth2AuthenticationToken;
import org.springframework.security.oauth2.core.oidc.user.DefaultOidcUser;
import org.springframework.security.oauth2.core.user.DefaultOAuth2User;
import org.springframework.security.web.AuthenticationEntryPoint;
import org.springframework.security.web.RedirectStrategy;
import org.springframework.security.web.authentication.SavedRequestAwareAuthenticationSuccessHandler;
import org.springframework.security.web.authentication.SimpleUrlAuthenticationFailureHandler;
import org.springframework.security.web.authentication.logout.CookieClearingLogoutHandler;
import org.springframework.security.web.csrf.CookieCsrfTokenRepository;
import org.springframework.security.web.csrf.CsrfLogoutHandler;
import org.springframework.security.web.savedrequest.RequestCache;
import org.springframework.stereotype.Service;

import javax.servlet.ServletException;
import javax.servlet.http.Cookie;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import javax.sql.DataSource;
import java.io.IOException;
import java.util.Date;
import java.util.Map;

@Service
@EnableWebSecurity
public class SecurityConfigurer extends WebSecurityConfigurerAdapter {
    RRUserRepository rrUserRepository;
    EmailAccountRepository emailAccountRepository;
    MyUserDetailsService userDetailsService;
    Environment environment;

    @Autowired(required = false)
    private org.springframework.security.oauth2.client.registration.ClientRegistrationRepository clientRegistrations;

    public SecurityConfigurer(RRUserRepository rrUserRepository, EmailAccountRepository emailAccountRepository,
                              MyUserDetailsService userDetailsService, Environment environment) {
        this.rrUserRepository = rrUserRepository;
        this.emailAccountRepository = emailAccountRepository;
        this.userDetailsService = userDetailsService;
        this.environment = environment;
    }


    @Bean(name = BeanIds.AUTHENTICATION_MANAGER)
    @Override
    public AuthenticationManager authenticationManagerBean() throws Exception {
        return super.authenticationManagerBean();
    }
    @Bean
    public PasswordEncoder encoder() {
        return new BCryptPasswordEncoder(12);
    }

    /**
     * This method fixed a weird issue where I was getting redirected to /logo192.png after login success
     */
    @Override
    public void configure(WebSecurity security){
        security.ignoring().antMatchers("/css/**","/images/**","/js/**","/static/**", "/logo192.png");
    }

    @Autowired
    public void initialize(AuthenticationManagerBuilder builder, DataSource dataSource) throws Exception {
        builder.jdbcAuthentication().dataSource(dataSource);
    }

    @Override
    protected void configure(HttpSecurity http) throws Exception {
        SimpleUrlAuthenticationFailureHandler handler = new SimpleUrlAuthenticationFailureHandler("/");

        // @formatter:off
        http.antMatcher("/**")
                .authorizeRequests(a -> a

                        .antMatchers(HttpMethod.GET, "/", "/passwordReset/*", "/index.html", "/welcome/**",
                                "/error", "/webjars/**", "/privacyPolicy/**", "/actuator/health",
                                "/manifest.json", "/static/**", "/logo512.png", "/favicon.ico",
                                "/roundups/**", "/api/roundups/**", "/api/roundupsMeta/**", "/spotifySuccess",
                                "/signup/**", "/login/**",  "/api/userdata/")
                        .permitAll()

                        .antMatchers(HttpMethod.PUT,"/copyConfig/**", "/spotifyState/**", "/spotifyRefresh", "/spotifyDevice","/logout").permitAll()

                        .antMatchers(HttpMethod.DELETE, "/spotifyDevice").permitAll()

                        .antMatchers(HttpMethod.POST,
                                "/", "/logout", "/login", "/login/**", "/signup", "/forgotPassword", "/test",
                                "/passwordReset/*", "/captcha", "/error", "/webjars/**").permitAll()

                        .anyRequest().authenticated()
                )
                .userDetailsService(userDetailsService)
                .exceptionHandling(e -> {
                    e.authenticationEntryPoint(new CustomAuth());
                })
                .logout(l -> l
                        .logoutUrl("/logout")
                        .addLogoutHandler(new CsrfLogoutHandler(CookieCsrfTokenRepository.withHttpOnlyFalse()))
                        .addLogoutHandler(new CookieClearingLogoutHandler("SESSION"))
                        .logoutSuccessUrl("/").permitAll()
                )
                .csrf(c -> c
                        .csrfTokenRepository(CookieCsrfTokenRepository.withHttpOnlyFalse())
                )
                ;
        if (clientRegistrations != null) {
            http.oauth2Login(o -> {
                            try {
                                o.failureHandler((request, response, exception) -> {
                                            request.getSession().setAttribute("error.message", exception.getMessage());
                                            handler.onAuthenticationFailure(request, response, exception);
                                        });
                                o.successHandler(new AuthSuccesHandler(rrUserRepository, emailAccountRepository, authenticationManagerBean()));
                            } catch (Exception e) {
                                throw new RuntimeException(e);
                            }
                        }
                );
        }
        // @formatter:on
    }
}


class CustomAuth implements AuthenticationEntryPoint {

    private static final Logger log = LoggerFactory.getLogger(CustomAuth.class);

    @Override
    public void commence(HttpServletRequest request, HttpServletResponse response,
                         AuthenticationException authException) throws IOException {

        log.error("auth error: {} : {}", request.getRequestURI(), authException.getMessage());
        if (request.getRequestURI().startsWith("/api")) {
            log.info("return 401");
            response.setStatus(HttpStatus.UNAUTHORIZED.value());
        } else {
            log.info("redirect to /welcome");
            response.sendRedirect("/welcome");
        }
    }
}

@Service
class AuthSuccesHandler extends SavedRequestAwareAuthenticationSuccessHandler {
    RRUserRepository rrUserRepository;
    EmailAccountRepository emailAccountRepository;
    AuthenticationManager authenticationManager;

    @Autowired
    public AuthSuccesHandler(RRUserRepository rrUserRepository, EmailAccountRepository emailAccountRepository, AuthenticationManager authenticationManager) {
        this.rrUserRepository = rrUserRepository;
        this.emailAccountRepository = emailAccountRepository;
        this.authenticationManager = authenticationManager;
    }


    @Override
    public void onAuthenticationSuccess(HttpServletRequest request, HttpServletResponse response,
                                        Authentication givenAuth) throws IOException, ServletException {
        DefaultOAuth2User principal = (DefaultOAuth2User) givenAuth.getPrincipal();
        RRUser authUser = createUserFromAuthentication(principal);

        response.addCookie(new Cookie("captcha", "false"));
        Cookie authCookie = new Cookie("auth", String.valueOf(true));
        authCookie.setPath("/");
        authCookie.setMaxAge(10000);
        response.addCookie(authCookie);

        var persistedAuth = (OAuth2AuthenticationToken) givenAuth;
        var user = new DefaultOAuth2User(persistedAuth.getAuthorities(), persistedAuth.getPrincipal().getAttributes(), "name");

        /*
         * Sets new OAuth2AuthenticationToken with mapped authorities
         */
        SecurityContextHolder.getContext()
                .setAuthentication(new OAuth2AuthenticationToken(user, persistedAuth.getAuthorities(), persistedAuth
                        .getAuthorizedClientRegistrationId()));

        response.sendRedirect("/index.html");
    }

    /**
     * This is for facebook
     * @param principal the principal
     */
    private RRUser createUserFromAuthentication(DefaultOAuth2User principal) {
        Map<String, Object> attributeMap = principal.getAttributes();
        RRUser user;
        String email;
        String username;
        String uniqueId;
        EntityProvider entityProvider;
        Boolean isEmailVerified = false;
        // get data from google
        String displayName = null;
        if (principal.getClass().equals(DefaultOidcUser.class)) {
            entityProvider = EntityProvider.GOOGLE;
            isEmailVerified = (Boolean) attributeMap.getOrDefault("email_verified", Boolean.FALSE);

            email = (String) attributeMap.getOrDefault("email", null);
            username = (String) attributeMap.getOrDefault("given_name", null);
            displayName = email == null ? username : email;
            uniqueId = (String) attributeMap.get("sub");
            user = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.GOOGLE, uniqueId);
        }
        // get data from facebook
        else {
            entityProvider = EntityProvider.FACEBOOK;
            email = (String) attributeMap.getOrDefault("email", "");
            username = (String) attributeMap.getOrDefault("name", email);
            uniqueId = (String) attributeMap.getOrDefault("id", "");
            displayName = username;
            user = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.FACEBOOK, uniqueId);
        }

        if (user == null) {
            user = new RRUser(displayName, entityProvider, uniqueId, isEmailVerified, new Date());
            user = rrUserRepository.saveAndFlush(user);

            if (isEmailVerified) {
                EmailAccount deliveryAccount = new EmailAccount(user, email);
                emailAccountRepository.save(deliveryAccount);
            }
        }
        return user;
    }
}