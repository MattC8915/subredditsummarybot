import Button from "react-bootstrap/Button";
import React from "react";

export default function RedditButton(props) {
    return (
        <Button id={"reddit_connect_button"} onClick={props.clickFunction}>
            {props.text}
        </Button>
    )
}