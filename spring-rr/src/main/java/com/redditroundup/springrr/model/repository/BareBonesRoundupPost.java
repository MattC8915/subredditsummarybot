package com.redditroundup.springrr.model.repository;

import com.google.gson.annotations.Expose;
import com.redditroundup.springrr.model.entity.OsRedditComment;
import com.redditroundup.springrr.model.entity.OsRedditPost;
import com.redditroundup.springrr.model.entity.OsRedditSuper;
import lombok.Getter;
import lombok.Setter;

import javax.persistence.Transient;
import java.math.BigInteger;
import java.util.List;


@Getter
@Setter
public class BareBonesRoundupPost {

    @Expose
    BigInteger roundupId;

    @Expose
    String postId;

    @Expose
    String commentId;

    @Expose
    BareBonesMatcher matcher;

    public BareBonesRoundupPost(Object obj) {
        Object[] arr = (Object[]) obj;
        this.roundupId = (BigInteger) arr[0];
        this.postId= (String) arr[1];
        this.commentId = (String) arr[2];
        this.matcher = new BareBonesMatcher(arr);
    }

    @Transient
    @Expose
    OsRedditPost post;

    @Transient
    @Expose
    OsRedditComment comment;



    @Transient
    @Expose
    OsRedditPost parentPost;
}
