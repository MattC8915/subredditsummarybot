package com.redditroundup.springrr.model;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.redditroundup.springrr.model.entity.RoundupPost;
import com.redditroundup.springrr.model.repository.BareBonesRoundupPost;
import org.junit.jupiter.api.Test;

import java.math.BigInteger;

import static org.assertj.core.api.Assertions.assertThat;

class RoundupPostExportTest {
    private final Gson gson = new GsonBuilder()
            .excludeFieldsWithoutExposeAnnotation().serializeNulls().create();

    @Test
    void entityExposesOnlyRoundupAndRedditFields() {
        JsonObject json = gson.toJsonTree(new RoundupPost()).getAsJsonObject();
        assertThat(json.keySet()).containsExactlyInAnyOrder(
                "id", "postId", "commentId", "matcherId", "post", "comment");
    }

    @Test
    void projectionExposesOnlyRoundupAndRedditFields() {
        Object[] row = {BigInteger.ONE, "post1", null,
                BigInteger.TWO, 1, "test", "upvotes", "POST"};
        BareBonesRoundupPost post = new BareBonesRoundupPost(row);
        JsonObject json = gson.toJsonTree(post).getAsJsonObject();
        assertThat(json.keySet()).containsExactlyInAnyOrder(
                "roundupId", "postId", "commentId", "matcher", "post", "comment", "parentPost");
    }
}
