package com.redditroundup.springrr.auth;

import com.redditroundup.springrr.enums.EntityProvider;
import com.redditroundup.springrr.model.entity.RRUser;
import com.redditroundup.springrr.model.repository.RRUserRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.security.core.userdetails.UserDetails;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.core.userdetails.UsernameNotFoundException;
import org.springframework.stereotype.Service;

@Service
public class MyUserDetailsService implements UserDetailsService {
    @Autowired
    RRUserRepository rrUserRepository;

    @Override
    public UserDetails loadUserByUsername(String username) throws UsernameNotFoundException {
        username = username.replaceFirst(EntityProvider.REDDIT_ROUNDUP + ": ", "")
                .replaceFirst(EntityProvider.GOOGLE + ": ", "")
                .replaceFirst(EntityProvider.FACEBOOK + ": ", "");
        RRUser user = rrUserRepository.findByProviderAndProviderUniqueId(EntityProvider.REDDIT_ROUNDUP, username);
        return new MyUserDetails(user);
    }

}