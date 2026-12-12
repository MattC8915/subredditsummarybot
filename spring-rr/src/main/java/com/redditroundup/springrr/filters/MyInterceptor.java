package com.redditroundup.springrr.filters;

import com.redditroundup.springrr.auth.MyUserDetails;
import com.redditroundup.springrr.model.entity.RRUser;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.lang.Nullable;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContext;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Component;
import org.springframework.web.context.request.WebRequestInterceptor;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.handler.HandlerInterceptorAdapter;
import org.springframework.web.servlet.handler.WebRequestHandlerInterceptorAdapter;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.lang.management.ManagementFactory;
import java.lang.management.RuntimeMXBean;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.stream.Collectors;

@Component
public class MyInterceptor extends WebRequestHandlerInterceptorAdapter {
    private static final Logger logger = LoggerFactory.getLogger(MyInterceptor.class);

    /**
     * Create a new WebRequestHandlerInterceptorAdapter for the given WebRequestInterceptor.
     *
     * @param requestInterceptor the WebRequestInterceptor to wrap
     */
    public MyInterceptor(WebRequestInterceptor requestInterceptor) {
        super(requestInterceptor);
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) {

        RuntimeMXBean bean = ManagementFactory.getRuntimeMXBean();

        Long userId = null;
        try {
            UsernamePasswordAuthenticationToken t = (UsernamePasswordAuthenticationToken) request.getUserPrincipal();
            MyUserDetails ud = (MyUserDetails) t.getPrincipal();
            userId = ud.getUser().getId();
        } catch (Exception e) {
            // ignore
        }
        SecurityContext context = SecurityContextHolder.getContext();
        try {
            if (userId == null && context != null) {
                Authentication auth = context.getAuthentication();
                MyUserDetails userDetails;
                userDetails = (MyUserDetails) auth.getPrincipal();
                RRUser user = userDetails.getUser();
                userId = user.getId();
            }
        } catch (Exception e) {
            // ignore
        }

        if (userId != null) {
//            String mapStr = request.getParameterMap().entrySet().stream().map(entry -> {
//                return String.format("%s = [%s]", entry.getKey(), String.join(", ", entry.getValue()));
//            }).collect(Collectors.joining(", "));
            MDC.put("user.id", String.format("[user: %s]", userId.toString()));
        } else {
            MDC.clear();
        }
        logger.info(String.format("[prehandle]: %s %s\trequest IP: %s", request.getMethod(),
                request.getRequestURI(), request.getRemoteHost()));
        return true;
    }

    @Override
    public void postHandle(HttpServletRequest request, HttpServletResponse response, Object handler,
                           @Nullable ModelAndView modelAndView) {

//        String sb = "[posthandle] !Status: " + response.getStatus() + "\t" +
//                " !URL: " + request.getRequestURI() + "\t" +
//                " !Method: " + request.getMethod() + "\t" +
//                " !Params: " +
//                request.getParameterMap().entrySet()
//                        .stream()
//                        .map(e -> e.getKey() + "=" + String.join(", ", e.getValue()))
//                        .collect(Collectors.joining(" "));
//        logger.info(sb);
    }
    @Override
    public void afterCompletion(HttpServletRequest request, HttpServletResponse response, Object handler,
                                Exception ex) {
//        String sb = "[aftercompletion] !Status: " + response.getStatus() + "\t" +
//                " !URI " + request.getRequestURI() + "\t" +
//                " !Method: " + request.getMethod() + "\t" +
////                " !X-4Ward: " + response.getHeader("X-Forwarded-For") + "\t" +
////                " !Location: " + response.getHeader("Location") + "\t" +
//                " !URL: " + request.getRequestURL() + "\t" +
//                "!Params: " +
//                request.getParameterMap().entrySet()
//                        .stream()
//                        .map(e -> e.getKey() + "=" + String.join(", ", e.getValue()))
//                        .collect(Collectors.joining(" "));
//
//        logger.info(sb);
//        MDC.clear();
    }

}