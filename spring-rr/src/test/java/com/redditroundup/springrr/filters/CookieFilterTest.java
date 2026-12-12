package com.redditroundup.springrr.filters;

import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.mock.web.MockHttpSession;
import org.springframework.security.authentication.AnonymousAuthenticationToken;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.AuthorityUtils;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.core.context.SecurityContextImpl;

import javax.servlet.ServletException;
import javax.servlet.http.Cookie;
import java.io.IOException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class CookieFilterTest {

    @org.junit.jupiter.api.AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private Cookie getAuthCookie(MockHttpServletResponse response) {
        return response.getCookie("auth");
    }

    private void runFilter(CookieFilter filter, MockHttpServletRequest request, MockHttpServletResponse response)
            throws ServletException, IOException {
        filter.doFilter(request, response, new MockFilterChain());
    }

    @Test
    void anonymousRequestDoesNotCreateSession() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertNull(request.getSession(false));
        assertEquals("false", getAuthCookie(response).getValue());
    }

    @Test
    void staleAuthCookieDoesNotCreateSession() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        request.setCookies(new Cookie("auth", "true"));
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertNull(request.getSession(false));
        assertEquals("false", getAuthCookie(response).getValue());
    }

    @Test
    void authenticatedPrincipalDoesNotCreateSession() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        UsernamePasswordAuthenticationToken authentication = new UsernamePasswordAuthenticationToken(
                "user", "password", AuthorityUtils.createAuthorityList("ROLE_USER"));
        request.setUserPrincipal(authentication);
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertNull(request.getSession(false));
        assertEquals("true", getAuthCookie(response).getValue());
    }

    @Test
    void authenticatedThreadSecurityContextDoesNotCreateSession() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        UsernamePasswordAuthenticationToken authentication = new UsernamePasswordAuthenticationToken(
                "user", "password", AuthorityUtils.createAuthorityList("ROLE_USER"));
        SecurityContextHolder.getContext().setAuthentication(authentication);
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertNull(request.getSession(false));
        assertEquals("true", getAuthCookie(response).getValue());
    }

    @Test
    void authenticatedSecurityContextSetsAuthCookieTrue() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        MockHttpSession session = new MockHttpSession();
        UsernamePasswordAuthenticationToken authentication = new UsernamePasswordAuthenticationToken(
                "user", "password", AuthorityUtils.createAuthorityList("ROLE_USER"));
        session.setAttribute("SPRING_SECURITY_CONTEXT", new SecurityContextImpl(authentication));
        request.setSession(session);
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertEquals(session, request.getSession(false));
        assertEquals("true", getAuthCookie(response).getValue());
    }

    @Test
    void anonymousSecurityContextSetsAuthCookieFalse() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        MockHttpSession session = new MockHttpSession();
        AnonymousAuthenticationToken authentication = new AnonymousAuthenticationToken(
                "key", "anonymous", AuthorityUtils.createAuthorityList("ROLE_ANONYMOUS"));
        session.setAttribute("SPRING_SECURITY_CONTEXT", new SecurityContextImpl(authentication));
        request.setSession(session);
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertEquals("false", getAuthCookie(response).getValue());
    }

    @Test
    void emptySecurityContextSetsAuthCookieFalse() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        MockHttpSession session = new MockHttpSession();
        session.setAttribute("SPRING_SECURITY_CONTEXT", new SecurityContextImpl());
        request.setSession(session);
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertEquals("false", getAuthCookie(response).getValue());
    }

    @Test
    void staticAssetDoesNotSetAuthCookieOrCreateSession() throws ServletException, IOException {
        CookieFilter filter = new CookieFilter();
        MockHttpServletRequest request = new MockHttpServletRequest();
        request.setRequestURI("/static/js/main.js");
        request.setCookies(new Cookie("auth", "true"));
        MockHttpServletResponse response = new MockHttpServletResponse();

        runFilter(filter, request, response);

        assertNull(request.getSession(false));
        assertNull(getAuthCookie(response));
    }
}