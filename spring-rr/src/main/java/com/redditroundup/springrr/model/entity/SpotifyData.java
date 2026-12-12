package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;

@Setter
@Entity
@Table(name = "spotify_data")
public class SpotifyData implements Serializable {
    @Serial
    private static final long serialVersionUID = 2L;

    @Getter
    @Id
    @GeneratedValue(strategy = GenerationType.SEQUENCE)
    @Column(name="id", columnDefinition = "serial")
    Long id;

    @Getter
    @Column
    String sessionId;

    @Getter
    @OneToOne
    @JoinColumn(name = "user_id", unique = true)
    RRUser user;

    @Column(name = "display_name")
    @Expose
    String displayName;

    @Getter
    @Column(name = "email")
    @Expose
    String email;

    @Getter
    @Column(name = "spotify_id", unique = true)
    @Expose
    String spotifyId;

    @Getter
    @Column(name = "device_id", nullable = true)
    @Expose
    String deviceId;


    public SpotifyData() {
    }

    public SpotifyData(RRUser user, String displayName, String email, String spotifyId, String deviceId) {
        this.user = user;
        this.displayName = displayName;
        this.email = email;
        this.spotifyId = spotifyId;
        this.deviceId = deviceId;
    }

    public String getDisplayName() {
        if (displayName == null) {
            return email;
        }
        return displayName;
    }

}