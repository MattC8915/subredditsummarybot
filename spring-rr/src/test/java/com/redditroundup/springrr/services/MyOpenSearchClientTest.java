package com.redditroundup.springrr.services;

import com.redditroundup.springrr.model.entity.OsRedditComment;
import com.redditroundup.springrr.model.entity.OsRedditSuper;
import com.redditroundup.springrr.model.repository.BareBonesRoundupPost;
import org.junit.jupiter.api.Test;
import org.opensearch.client.opensearch.OpenSearchClient;
import org.opensearch.client.opensearch.core.SearchRequest;
import org.opensearch.client.opensearch.core.SearchResponse;
import org.opensearch.client.opensearch.core.search.Hit;
import org.opensearch.client.opensearch.core.search.TotalHitsRelation;

import java.math.BigInteger;
import java.util.Collections;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class MyOpenSearchClientTest {
    @Test
    @SuppressWarnings("unchecked")
    void referencedCommentLoadsWithoutParentPostDocument() throws Exception {
        OpenSearchClient client = mock(OpenSearchClient.class);
        OsRedditComment comment = new OsRedditComment();
        comment.setId("comment-1");
        comment.setParent_post_id("parent-1");
        comment.setParent_title("Stored parent title");
        comment.setParent_url("https://reddit.com/r/python/comments/parent-1");
        comment.setParent_flair("Discussion");
        Hit<OsRedditSuper> hit = new Hit.Builder<OsRedditSuper>()
                .index("comments2")
                .id("comment-1")
                .source(comment)
                .build();
        SearchResponse<OsRedditSuper> response = new SearchResponse.Builder<OsRedditSuper>()
                .took(1)
                .timedOut(false)
                .shards(shards -> shards.total(1).successful(1).failed(0))
                .hits(hits -> hits
                        .total(total -> total.value(1).relation(TotalHitsRelation.Eq))
                        .hits(hit))
                .build();
        when(client.search(any(SearchRequest.class), eq(OsRedditSuper.class))).thenReturn(response);

        MyOpenSearchClient service = new MyOpenSearchClient();
        service.client = client;
        BareBonesRoundupPost roundupPost = new BareBonesRoundupPost(new Object[]{
                BigInteger.ONE,
                null,
                "comment-1",
                BigInteger.TEN,
                1,
                "Comments",
                "score",
                "comments",
        });

        service.attachRedditObjects(Collections.singletonList(roundupPost));

        assertThat(roundupPost.getPost()).isNull();
        assertThat(roundupPost.getParentPost()).isNull();
        assertThat(roundupPost.getComment()).isSameAs(comment);
        assertThat(roundupPost.getComment().getParent_title()).isEqualTo("Stored parent title");
        assertThat(roundupPost.getComment().getParent_url())
                .isEqualTo("https://reddit.com/r/python/comments/parent-1");
        assertThat(roundupPost.getComment().getParent_flair()).isEqualTo("Discussion");
        String apiJson = new JsonService().objectToJsonString(roundupPost);
        assertThat(apiJson).contains("\"comment\"");
        assertThat(apiJson).contains("\"parent_title\":\"Stored parent title\"");
        assertThat(apiJson).doesNotContain("\"post\"");
        assertThat(apiJson).doesNotContain("\"parentPost\"");
        verify(client).search(any(SearchRequest.class), eq(OsRedditSuper.class));
    }
}