import React from "react";
import {render, screen} from "@testing-library/react";
import RedditComment from "./RedditComment";
import {
    defaultRoundup,
    roundupReducer,
    SET_ROUNDUP_POSTS
} from "../../util/context/SubredditConfigContext";

jest.mock("./RedditPost", () => ({
    getRedditPermalink: permalink => permalink
}));
jest.mock("./FlairAndTitle", () => ({post}) => (
    <a data-testid="comment-parent" href={post.url}>
        {post.flair}:{post.title}
    </a>
));
jest.mock("./RedditMarkdown", () => () => null);
jest.mock("../Anchor", () => ({children, href}) => <a href={href}>{children}</a>);

test("renders parent context stored on comment without parent post object", () => {
    render(<RedditComment comment={{
        id: "comment-1",
        subreddit: "python",
        parent_url: "https://reddit.com/r/python/comments/parent-1",
        parent_flair: "Discussion",
        parent_title: "Stored parent title",
        permalink: "/r/python/comments/parent-1/comment-1",
        author: "reader",
        created_utc: 1780000000,
        score: 5,
        body: "A saved comment"
    }}/>);

    expect(screen.getByTestId("comment-parent"))
        .toHaveAttribute("href", "https://reddit.com/r/python/comments/parent-1");
    expect(screen.getByTestId("comment-parent"))
        .toHaveTextContent("Discussion:Stored parent title");
});

test("selects and renders a comment-only API roundup item", () => {
    const comment = {
        id: "comment-1",
        is_comment: true,
        subreddit: "python",
        parent_url: "https://reddit.com/r/python/comments/parent-1",
        parent_flair: "Discussion",
        parent_title: "Stored parent title",
        permalink: "/r/python/comments/parent-1/comment-1",
        author: "reader",
        created_utc: 1780000000,
        score: 5,
        body: "A saved comment"
    };
    const apiPayload = {
        matchers: [{id: 10, priority: 1, sort: "score"}],
        posts: [{
            roundupId: 1,
            postId: null,
            commentId: "comment-1",
            post: null,
            parentPost: null,
            comment,
            matcher: {id: 10}
        }]
    };

    const state = roundupReducer(defaultRoundup, {
        type: SET_ROUNDUP_POSTS,
        rid: 1,
        payload: apiPayload
    });
    const selectedComment = state.roundups[1].posts[10][0];
    render(<RedditComment comment={selectedComment}/>);

    expect(selectedComment.id).toBe("comment-1");
    expect(screen.getByTestId("comment-parent"))
        .toHaveTextContent("Discussion:Stored parent title");
});