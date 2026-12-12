import React from "react";
import {render, screen, fireEvent, waitFor} from "@testing-library/react";
import AddSubreddit from "./AddSubreddit";
import AllRoundups from "../pages/AllRoundups";
import {SubredditConfigContext} from "../../util/context/SubredditConfigContext";
import {VerifiedAccountsContext} from "../../util/context/VerifiedAccountsContext";
import {HttpContext} from "../../util/hooks/useHttp";

jest.mock("@reach/router", () => ({useNavigate: () => jest.fn()}));
jest.mock("../../util/context/SubredditConfigContext", () => ({SubredditConfigContext: require("react").createContext(null)}));
jest.mock("../../util/context/VerifiedAccountsContext", () => ({VerifiedAccountsContext: require("react").createContext(null)}));
jest.mock("../../util/context/MyToastContext", () => ({MyToastContext: require("react").createContext(null)}));
jest.mock("../../util/hooks/useHttp", () => ({HttpContext: require("react").createContext(null)}));
jest.mock("../../util/hooks/useSessionStorage", () => ({useStateWithSessionStorage: (key, value) => require("react").useState(value)}));
jest.mock("../../util/Util", () => ({cloneDeep: value => JSON.parse(JSON.stringify(value))}));
jest.mock("../../util/ConvertJson", () => ({}));
jest.mock("../RedditButton", () => () => null);
jest.mock("../roundup/ViewRoundup", () => () => <div>Saved roundup</div>);
jest.mock("../CollapsableCard", () => ({body}) => <div>{body}</div>);
jest.mock("semantic-ui-react", () => ({Dropdown: require("react").forwardRef((props, ref) => <div>
    <input aria-label="Search" value={props.searchQuery} onChange={e => props.onSearchChange(e, {searchQuery: e.target.value})}/>
    <span>{props.noResultsMessage}</span>
</div>)}));

function wrap(child, state = {}, sendRequest = jest.fn()) {
    return <HttpContext.Provider value={{sendRequest}}>
        <VerifiedAccountsContext.Provider value={{loggedIn: true, reddit: {username: "test"}, subredditList: []}}>
            <SubredditConfigContext.Provider value={state}>{child}</SubredditConfigContext.Provider>
        </VerifiedAccountsContext.Provider>
    </HttpContext.Provider>;
}

test("roundup fetch errors replace the empty message", () => {
    render(wrap(<AllRoundups/>, {roundupLoadError: true, roundupData: {loadedMeta: true, metaBySub: {}}}));
    expect(screen.queryByText("We couldn't load your roundups. Please refresh the page to try again.")).not.toBeNull();
    expect(screen.queryByText("You don't have any roundups yet")).toBeNull();
});

test("search failures show error copy and allow the same query to retry", async () => {
    const sendRequest = jest.fn().mockRejectedValueOnce(new Error("Network failure")).mockResolvedValue([]);
    render(wrap(<AddSubreddit subConfigs={[]}/>, {}, sendRequest));
    fireEvent.change(screen.getByLabelText("Search"), {target: {value: "cats"}});
    await waitFor(() => expect(screen.queryByText("Error searching subreddits. Please try again")).not.toBeNull());
    expect(screen.queryByText("No results found")).toBeNull();
    fireEvent.change(screen.getByLabelText("Search"), {target: {value: ""}});
    fireEvent.change(screen.getByLabelText("Search"), {target: {value: "cats"}});
    await waitFor(() => expect(sendRequest).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText("No results found")).not.toBeNull());
    expect(screen.queryByText("Error searching subreddits. Please try again")).toBeNull();
});