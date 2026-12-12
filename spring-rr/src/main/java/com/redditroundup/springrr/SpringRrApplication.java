package com.redditroundup.springrr;

import com.redditroundup.springrr.model.repository.RRUserRepository;
import com.redditroundup.springrr.services.MyOpenSearchClient;
import com.redditroundup.springrr.rest.NavController;
import com.redditroundup.springrr.services.JsonService;
import lombok.extern.slf4j.Slf4j;
import org.apache.catalina.Context;
import org.apache.tomcat.util.http.Rfc6265CookieProcessor;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.web.embedded.tomcat.TomcatServletWebServerFactory;
import org.springframework.boot.web.servlet.server.ServletWebServerFactory;
import org.springframework.cache.CacheManager;
import org.springframework.cache.annotation.EnableCaching;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.scheduling.annotation.EnableAsync;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;

import javax.servlet.http.HttpServletRequest;


@Controller
@EnableJpaRepositories(basePackages="com.redditroundup.springrr.model.repository")
@EntityScan(basePackages="com.redditroundup.springrr.model.entity")
@SpringBootApplication
@EnableCaching
@EnableAsync
@Slf4j
public class SpringRrApplication extends NavController {
//	Logger logger = LoggerFactory.getLogger(OauthTokenRepository.class);

	@Bean
	public ServletWebServerFactory servletContainer() {
		return new TomcatServletWebServerFactory() {
			@Override
			protected void postProcessContext(Context context) {
				Rfc6265CookieProcessor rfc6265CookieProcessor = new Rfc6265CookieProcessor();
				rfc6265CookieProcessor.setSameSiteCookies("Strict");
				context.setCookieProcessor(rfc6265CookieProcessor);
			}
		};
	}

	public static void main(String[] args) throws Exception {
		ConfigurableApplicationContext context = SpringApplication.run(SpringRrApplication.class, args);

	}

//
//	@Bean
//	ApplicationRunner applicationRunner(@Value("${my.server.version}") String valueDoesNotExist) {
//		return args -> {
//            log.info("new message from application.properties {}", valueDoesNotExist);
//			log.info("constant {}", ENVIRONMENT);
//		};
//	}
//
//	@Bean(name = "apprunner2")
//	ApplicationRunner applicationRunner(Environment environment) {
//		return args -> {
//            log.info("message from application.properties {}", environment.getProperty("base.url"));
//			log.info("other constant {}", R4R_BASE_URL);
//		};
//	}

	public SpringRrApplication(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
		super(rrUserRepository, jsonService, cacheManager);
	}

	@GetMapping("/")
	public ModelAndView homeRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, null, true);
	}

	@GetMapping("/welcome/login")
	public ModelAndView loginRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, null, true);
	}

	@GetMapping("/welcome/signup")
	public ModelAndView signupRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, null, true);
	}

	@GetMapping("/welcome")
	public ModelAndView welcomeRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, null, true);
	}

	@GetMapping("/profile")
	public ModelAndView profileRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "profile", true);
	}

	@GetMapping("/roundups")
	public ModelAndView roundupsRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "roundups", true);
	}

	@GetMapping("/roundups/{rid}")
	public ModelAndView roundupRedirect(@PathVariable String rid, @AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "roundups/" + rid, true);
	}

	@GetMapping("/about")
	public ModelAndView aboutRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "about", true);
	}

	@GetMapping("/privacypolicy")
	public ModelAndView privacyPolicyRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "privacypolicy", true);
	}

	@GetMapping("/forgotPassword")
	public ModelAndView forgotPasswordRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "forgotPassword", true);
	}

	@GetMapping("/passwordReset/{code}")
	public ModelAndView profileRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 @PathVariable(name="code") String code, RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, "passwordReset/" + code, true);
	}


	@GetMapping("/editConfig")
	public ModelAndView editConfigRedirect(@AuthenticationPrincipal OAuth2AuthenticatedPrincipal principal,
									 RedirectAttributes attributes) {
		return navToCorrectLocation(principal, attributes, null, true);
	}

	@GetMapping("/login")
	public ModelAndView getLogin(HttpServletRequest request) {
		return new ModelAndView("redirect:/index.html");
	}

	@GetMapping("/error")
	@PutMapping("/error")
	public ModelAndView error(HttpServletRequest request) {
		String message = (String) request.getSession().getAttribute("error.message");
		request.getSession().removeAttribute("error.message");
		return new ModelAndView("redirect:/");
	}

}