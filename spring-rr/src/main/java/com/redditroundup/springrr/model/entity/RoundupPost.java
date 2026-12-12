package com.redditroundup.springrr.model.entity;

import com.google.gson.annotations.Expose;
import lombok.Data;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.*;
import java.io.Serial;
import java.io.Serializable;
import java.util.List;



@Getter
@Setter
@Data
@Entity
@Table(name = "roundup_posts")
public class RoundupPost implements Serializable {

    @Serial
    private static final long serialVersionUID = 1L;

    public RoundupPost() {}

    @Id
    @GeneratedValue(strategy = GenerationType.AUTO)
    @Column(name="id")
    @Expose
    private Long id;

    
    @ManyToOne()
    @JoinColumn(name = "roundup_id")
    private Roundup roundup;

    
    @Column(name = "post_id")
    @Expose
    private String postId;

    
    @Column(name = "comment_id")
    @Expose
    private String commentId;

    
    @OneToOne()
    @JoinColumn(name = "matcher_id")
//    @Expose
    private Matcher matcher;

    @Transient
    @Expose
    private Long matcherId;


    
    @Transient
    @Expose
    OsRedditPost post;

    @Transient
    @Expose
    OsRedditComment comment;


    public int hashCode() {
        return toString().hashCode();

    }
    public String toString() {
        return String.format("Matcher: [%s] type: [%s] id: [%s}",
                this.matcherId,
                this.postId == null ? "comment" : "post",
                this.postId == null ? this.commentId : this.postId);
    }
}
