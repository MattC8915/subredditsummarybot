import React from "react";
import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import ProfilePage from "./ProfilePage";
import {VerifiedAccountsContext} from "../../util/context/VerifiedAccountsContext";
import {HttpContext} from "../../util/hooks/useHttp";
import {MyToastContext} from "../../util/context/MyToastContext";
import {SpotifyContext} from "../media_queue/spotify/SpotifyConnect";

jest.mock("../../util/hooks/useResetScroll", () => () => {});
jest.mock("../media_queue/spotify/SpotifyConnect", () => ({
    SpotifyContext: require("react").createContext(null)
}));

test("messaging restrictions give generic bot guidance and retain the retry action", async () => {
    const redditAccount = {username: "example_reader", messageError: "NOT_WHITELISTED_BY_USER_MESSAGE"};
    const sendRequest = jest.fn().mockResolvedValue({username: "example_reader"});
    const setRedditAccount = jest.fn();
    const addToast = jest.fn();
    const {container} = render(
        <HttpContext.Provider value={{sendRequest}}>
            <MyToastContext.Provider value={{addToast}}>
                <VerifiedAccountsContext.Provider value={{
                    reddit: redditAccount, delivery: "reddit", spotifyAuth: {}, setRedditAccount,
                    email: {username: "reader@example.invalid", isVerified: true}
                }}>
                    <SpotifyContext.Provider value={{spotifyConnect: {api: {goToSpotifyAuthUrl: jest.fn()}}}}>
                        <ProfilePage/>
                    </SpotifyContext.Provider>
                </VerifiedAccountsContext.Provider>
            </MyToastContext.Provider>
        </HttpContext.Provider>
    );

    expect(container).not.toHaveTextContent(/SubredditSummarybot/i);
    expect(screen.getByText(/Add this deployment's bot account/)).toBeInTheDocument();
    expect(screen.getByRole("link", {name: "to your whitelist here."}))
        .toHaveAttribute("href", "https://new.reddit.com/settings/messaging");
    fireEvent.click(screen.getByRole("button", {name: "Click Here"}));
    expect(sendRequest).toHaveBeenCalledWith("/redditTest", "PUT");
    await waitFor(() => expect(setRedditAccount).toHaveBeenCalledWith({
        username: "example_reader", subscribedTo: null
    }));
    expect(addToast).toHaveBeenCalledWith("It worked!", "SUCCESS");
});
