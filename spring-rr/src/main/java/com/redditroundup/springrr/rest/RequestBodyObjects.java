package com.redditroundup.springrr.rest;

import com.redditroundup.springrr.enums.DeliveryMethod;
import lombok.Getter;
import lombok.Setter;

@Setter
@Getter
class PasswordChange {
    private String oldPassword;
    private String newPassword;

    public PasswordChange(String oldPassword, String newPassword) {
        this.oldPassword = oldPassword;
        this.newPassword = newPassword;
    }
    public PasswordChange(){}

}

@Setter
@Getter
class SignupObject {
    private String username;
    private String password;
    private String roundupSignup;

    public SignupObject(String username, String password, String roundupSignup) {
        this.username = username;
        this.password = password;
        this.roundupSignup = roundupSignup;
    }
    public SignupObject(){}

    public String toString() {
        return String.format("username: %s", username);
    }
}

@Setter
@Getter
class ForgotPassword {
    private String username;
    private DeliveryMethod deliveryMethod;

    public ForgotPassword(String username, DeliveryMethod deliveryMethod) {
        this.username = username;
        this.deliveryMethod = deliveryMethod;
    }
    public ForgotPassword(){}

}

@Setter
@Getter
class EmailRequest {
    String email;

    public EmailRequest(String email) {
        this.email = email;
    }
    public EmailRequest() { }
}

@Setter
@Getter
class CaptchaRequest {
    String responseKey;

    public CaptchaRequest(String responseKey) {
        this.responseKey = responseKey;
    }
    public CaptchaRequest() { }
}