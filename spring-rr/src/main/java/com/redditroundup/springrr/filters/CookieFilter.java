package com.redditroundup.springrr.filters;

import org.springframework.security.authentication.AnonymousAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContext;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.GenericFilterBean;

import javax.servlet.*;
import javax.servlet.http.Cookie;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import javax.servlet.http.HttpSession;
import java.io.IOException;
import java.security.Principal;
import java.util.Arrays;
import java.util.Optional;

@Component
class CookieFilter extends GenericFilterBean {

    private static final String[] SKIP_AUTH_COOKIE_PATHS = {
            "/static/",
            "/css/",
            "/images/",
            "/js/",
            "/favicon.ico",
            "/logo192.png",
            "/logo512.png",
            "/manifest.json"
    };

    public Optional<Cookie> findCookieByName(String name, HttpServletRequest request) {
        Cookie[] cookies = request.getCookies();
        if (cookies != null) {
            return Arrays.stream(cookies)
                    .filter(x -> x.getName().equals(name))
                    .findFirst();
        }
        return Optional.empty();
    }

    private boolean isAuthenticated(Authentication authentication) {
        return authentication != null
                && authentication.isAuthenticated()
                && !(authentication instanceof AnonymousAuthenticationToken);
    }

    private boolean isAuthenticated(Principal principal) {
        return principal instanceof Authentication && isAuthenticated((Authentication) principal);
    }

    private boolean hasAuthenticatedSecurityContext(HttpServletRequest request) {
        HttpSession session = request.getSession(false);
        if (session == null) {
            return false;
        }

        Object securityContext = session.getAttribute("SPRING_SECURITY_CONTEXT");
        if (!(securityContext instanceof SecurityContext)) {
            return false;
        }

        return isAuthenticated(((SecurityContext) securityContext).getAuthentication());
    }

    private boolean shouldSkipAuthCookie(HttpServletRequest request) {
        String path = request.getRequestURI();
        for (String skipPath : SKIP_AUTH_COOKIE_PATHS) {
            if (path.equals(skipPath) || path.startsWith(skipPath)) {
                return true;
            }
        }
        return false;
    }

    @Override
    public void doFilter(ServletRequest request, ServletResponse response, FilterChain chain) throws IOException, ServletException {
        // look for the SESSION cookie
        HttpServletRequest httpRequest = (HttpServletRequest) request;
        HttpServletResponse resp = (HttpServletResponse) response;
        if (shouldSkipAuthCookie(httpRequest)) {
            chain.doFilter(request, response);
            return;
        }

        // check if there is already an 'auth' cookie in the request
        Optional<Cookie> existingAuthCookie = findCookieByName("auth", httpRequest);
        existingAuthCookie.ifPresent(cookie -> {
            // if it exists, set max age to 0 so it gets deleted
            cookie.setMaxAge(0);
//            resp.addCookie(cookie);
        });

        // check if request is authenticated
        Principal principal = httpRequest.getUserPrincipal();
        boolean authenticated = isAuthenticated(principal)
                || isAuthenticated(SecurityContextHolder.getContext().getAuthentication())
                || hasAuthenticatedSecurityContext(httpRequest);
        // create a new 'auth' cookie and add to the response
        String value = String.valueOf(authenticated);
        Cookie authCookie = new Cookie("auth", value);
        authCookie.setPath("/");
        authCookie.setMaxAge(10000);
        resp.addCookie(authCookie);
        if (authenticated) {
            logger.info("Setting auth cookie to " + value);
        }
        chain.doFilter(request, response);
    }

}