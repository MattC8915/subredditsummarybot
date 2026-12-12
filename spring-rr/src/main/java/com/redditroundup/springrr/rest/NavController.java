package com.redditroundup.springrr.rest;


import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import com.redditroundup.springrr.services.JsonService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.cache.CacheManager;
import org.springframework.security.oauth2.core.OAuth2AuthenticatedPrincipal;
import org.springframework.stereotype.Controller;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.support.RedirectAttributes;

@Controller
public class NavController extends ControllerHelper {


    private static final Logger log = LoggerFactory.getLogger(NavController.class);

    protected CacheManager cacheManager;
    protected RRUserRepository rrUserRepository;
    protected JsonService jsonService;

    public NavController(RRUserRepository rrUserRepository, JsonService jsonService, CacheManager cacheManager) {
        super(rrUserRepository, jsonService, cacheManager);
        this.jsonService = jsonService;
        this.rrUserRepository = rrUserRepository;
    }
    /**
     * Redirects to /index.html (the React entry point) and sets the navTo attribute to...
     *  /login if the user is not authenticated
     *  else:
     *  the given default nav location
     * @param principal the user principal
     * @param attributes attributes to hold the navTo variable
     * @param navLocation where an authenticated user will be sent to
     * @return a ModelAndView object with redirect and navTo set
     */
    public ModelAndView navToCorrectLocation(OAuth2AuthenticatedPrincipal principal, RedirectAttributes attributes,
                                             String navLocation, boolean ignoreAuth) {
        RRUser user = getUserFromPrincipal(principal);
        log.info("Redirect to index, nav to location: {}", navLocation);
        if (user == null && !ignoreAuth) {
            attributes.addAttribute("navTo", "welcome");
        } else if (navLocation != null){
            attributes.addAttribute("navTo", navLocation);
        }
        return new ModelAndView("redirect:/index.html");
    }
}