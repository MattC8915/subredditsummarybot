import React from "react";
import {fireEvent, render, screen, waitFor} from "@testing-library/react";

import {GaContext} from "../../../App";
import {MyToastContext} from "../../../util/context/MyToastContext";
import {MediaQueueWrapperContext} from "../state/MediaQueueWrapper";
import {CustomIframe} from "./CustomIframe";

jest.mock("react-player/lazy", () => {
    let React = require("react");
    return React.forwardRef((props, ref) =>
        <button ref={ref} type="button" onClick={() => props.onError({message: "widget error"})}>
            SoundCloud widget
        </button>);
});

jest.mock("../../../App", () => {
    let React = require("react");
    return {GaContext: React.createContext({})};
});
jest.mock("../state/MediaQueueWrapper", () => {
    let React = require("react");
    return {MediaQueueWrapperContext: React.createContext({})};
});
jest.mock("../../roundup/EmbeddedRedditPost", () => () => null);
jest.mock("../spotify/R4RSpotifyPlayer", () => ({R4RSpotifyPlayer: () => null}));
jest.mock("./UseWindowDimensions", () => () => ({width: 1000, height: 800}));
jest.mock("../../../util/hooks/useDetectMobileScreen", () => () => ({isMobile: false}));

function renderPlayer(url = "https://soundcloud.com/rico_nasty/sets/rx-22272255") {
    let queueContext = {
        data: {isMuted: false, shouldBePlaying: true},
        getCurrentItem: jest.fn(() => ({src: url, post: {title: "Rico Nasty - RX"}})),
        getEmbedUrlForCurrentItem: jest.fn(() => url),
        setPlayingDisplay: jest.fn(),
        setPausedDisplay: jest.fn(),
        nextQueueItem: jest.fn(),
        disablePlayButtonToggle: jest.fn()
    };
    let toastContext = {addToast: jest.fn()};

    render(
        <GaContext.Provider value={{logger: jest.fn()}}>
            <MyToastContext.Provider value={toastContext}>
                <MediaQueueWrapperContext.Provider value={queueContext}>
                    <CustomIframe onEnd={jest.fn()}/>
                </MediaQueueWrapperContext.Provider>
            </MyToastContext.Provider>
        </GaContext.Provider>
    );

    return {queueContext, toastContext};
}

test("stops a failed SoundCloud embed and offers the original link", async () => {
    let {queueContext, toastContext} = renderPlayer();

    fireEvent.click(screen.getByRole("button", {name: "SoundCloud widget"}));

    expect(await screen.findByRole("alert")).toHaveTextContent(
        "SoundCloud could not play this item in the embedded player.");
    expect(screen.getByRole("link", {name: "Open on SoundCloud"})).toHaveAttribute(
        "href", "https://soundcloud.com/rico_nasty/sets/rx-22272255");
    expect(queueContext.setPausedDisplay).toHaveBeenCalledTimes(1);
    expect(queueContext.disablePlayButtonToggle).toHaveBeenLastCalledWith(true);
    expect(toastContext.addToast).toHaveBeenCalledWith(
        expect.stringContaining("SoundCloud could not play this item"), "ERROR");
    await waitFor(() => expect(screen.queryByRole("button", {name: "SoundCloud widget"})).not.toBeInTheDocument());
});