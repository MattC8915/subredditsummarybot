//package com.redditroundup.springrr.model.entity;
//
//import lombok.Getter;
//import lombok.Setter;
//
//import javax.persistence.Id;
//import java.io.Serializable;
//import java.util.Objects;
//
//@Setter
//@Getter
//public class RoundupPostsId implements Serializable {
//    private Integer roundupId;
//    private String redditPost;
//    private String redditComment;
//    private Integer matcherId;
//
//    public RoundupPostsId() {}
//    public RoundupPostsId(Integer roundupId, String redditPost, String redditComment, Integer matcherId) {
//        this.roundupId = roundupId;
//        this.redditPost = redditPost;
//        this.redditComment = redditComment;
//        this.matcherId = matcherId;
//    }
//
//    @Override
//    public boolean equals(Object o) {
//        if (this == o) return true;
//        if (o == null || getClass() != o.getClass()) return false;
//        RoundupPostsId roundupPostsId = (RoundupPostsId) o;
//        return roundupId.equals(roundupPostsId.roundupId) &&
//                matcherId.equals(roundupPostsId.matcherId) &&
//                (redditComment == null || roundupPostsId.redditComment == null || redditComment.equals(roundupPostsId.redditComment)) &&
//                (redditPost == null || roundupPostsId.redditPost == null || redditPost.equals(roundupPostsId.redditPost));
//    }
//
//    @Override
//    public int hashCode() {
//        return Objects.hash(roundupId, redditComment, redditPost, matcherId);
//    }
//
//}