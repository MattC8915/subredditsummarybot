import React from "react";
import {fireEvent, render, screen} from "@testing-library/react";
import RedditButton from "./RedditButton";
import RedditLink from "./roundup/RedditLink";

jest.mock("./Anchor", () => ({children, ...props}) => <a {...props}>{children}</a>);

test("Reddit connection retains its accessible action and click handler without a logo", () => {
    const clickFunction = jest.fn();
    const {container} = render(<RedditButton text="Connect to Reddit" clickFunction={clickFunction}/>);
    fireEvent.click(screen.getByRole("button", {name: "Connect to Reddit"}));
    expect(clickFunction).toHaveBeenCalledTimes(1);
    expect(container.querySelector("img")).toBeNull();
});

test("post links identify Reddit in text without redistributing its logo", () => {
    const {container} = render(<RedditLink post={{permalink: "/r/example/comments/post", score: 4, num_comments: 2}}/>);
    expect(screen.getByRole("link", {name: /Reddit/})).toHaveAttribute(
        "href", "https://reddit.com/r/example/comments/post");
    expect(container.querySelector("img")).toBeNull();
});

test("hideIcon still suppresses the Reddit badge", () => {
    render(<RedditLink hideIcon post={{permalink: "/r/example/comments/post", score: 4, num_comments: 2}}/>);
    expect(screen.queryByText("Reddit")).not.toBeInTheDocument();
});
