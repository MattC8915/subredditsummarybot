package com.redditroundup.springrr.model.entity;

import com.redditroundup.springrr.enums.DeliveryMethod;

import java.io.Serializable;

public interface DeliveryAccount extends Serializable {
    void setId(Long id) ;

    Long getId() ;

    String getUsername() ;

    void setUsername(String username) ;

    DeliveryMethod getDeliveryMethod() ;

    Boolean getVerified() ;

    void setVerified(Boolean verified) ;

    RRUser getUser() ;

    void setUser(RRUser user) ;

}