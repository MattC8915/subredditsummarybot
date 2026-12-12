package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.enums.DeliveryMethod;
import com.redditroundup.springrr.enums.EntityProvider;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;

import static com.redditroundup.springrr.enums.Constants.MAX_PASSWORD_LENGTH;

@Getter
@Setter
@Entity
@Table(
        name="rruser",
        uniqueConstraints = {
                @UniqueConstraint(
                        name = "unique_id_per_provider",
                        columnNames = {"provider_unique_id", "provider"}
                        )
        }
)
public class RRUser implements Serializable {

    @Serial
    private static final long serialVersionUID = 2L;

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    private Long id;

    @OneToOne(fetch = FetchType.EAGER, mappedBy = "user", cascade = CascadeType.ALL)
    RedditAccount redditAccount;

    @OneToOne(fetch = FetchType.EAGER, mappedBy = "user", cascade = CascadeType.ALL)
    EmailAccount emailAccount;

    @OneToOne(fetch = FetchType.EAGER, mappedBy = "user", cascade = CascadeType.ALL)
    SpotifyData spotifyData;

    @Column(length = MAX_PASSWORD_LENGTH)
    private String password;

    private boolean enabled;
    private boolean tokenExpired;
    private boolean isEmailVerified;

    @Temporal(TemporalType.DATE)
    private Date signupDate;

    @Expose
    @Column(name="username")
    private String username;

    @Expose
    private EntityProvider provider;

    @Column(nullable = false, name = "provider_unique_id")
    private String providerUniqueId;

    @OneToMany(mappedBy = "user", cascade = CascadeType.ALL)
    private List<Config> configs;

    @OneToMany(mappedBy = "user", cascade = CascadeType.ALL)
    private List<OauthToken> oauthTokens;

    @Column(name = "delivery")
    private String deliveryMethod;

    @OneToMany(mappedBy = "user", cascade = CascadeType.ALL)
    private List<UserFeedback> userFeedback;

    public RRUser(String password, String username, EntityProvider provider, String providerUniqueId,
                  boolean isEmailVerified, Date signupDate, String deliveryMethod) {
        this.password = password;
        this.username = username;
        this.provider = provider;
        this.providerUniqueId = providerUniqueId;
        this.isEmailVerified = isEmailVerified;
        this.tokenExpired = false;
        this.enabled = true;
        this.signupDate = signupDate;
        this.deliveryMethod = deliveryMethod;
    }

    public RRUser() {

    }

    /**
     * For fb or google users
     */
    public RRUser(String username, EntityProvider provider, String providerUniqueId,
                  boolean isEmailVerified, Date date) {
        this.username = username;
        this.provider = provider;
        this.providerUniqueId = providerUniqueId;
        this.isEmailVerified = isEmailVerified;
        this.tokenExpired = false;
        this.enabled = true;
        this.signupDate = date;
    }


    public DeliveryAccount getDeliveryAccount(DeliveryMethod deliveryMethod) {
        return DeliveryMethod.REDDIT.name().equalsIgnoreCase(deliveryMethod.toString())
                ? this.getRedditAccount()
                : this.getEmailAccount();
    }
    public DeliveryAccount getDeliveryAccount() {
        return DeliveryMethod.REDDIT.name().equalsIgnoreCase(this.getDeliveryMethod())
            ? this.getRedditAccount()
            : this.getEmailAccount();
    }

    public List<DeliveryAccount> getDeliveryAccounts() {
        ArrayList<DeliveryAccount> list = new ArrayList<DeliveryAccount>();
        if (this.emailAccount != null) {
            list.add(this.emailAccount);
        }
        if (this.redditAccount != null) {
            list.add(this.redditAccount);
        }
        return list;
    }

    public String toString() {
        // IMPORTANT: if you change this you also need to change this MyUserDetails#loadUserByUsername
        return String.format("%s: %s", this.getProvider().toString(), this.getProviderUniqueId());
    }
}
