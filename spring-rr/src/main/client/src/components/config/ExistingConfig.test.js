import React from "react";
import {render, screen} from "@testing-library/react";
import ExistingConfig from "./ExistingConfig";
import {SubredditConfigContext} from "../../util/context/SubredditConfigContext";
import {VerifiedAccountsContext} from "../../util/context/VerifiedAccountsContext";

jest.mock("@reach/router", () => ({useNavigate: () => jest.fn()}));
jest.mock("../../util/context/SubredditConfigContext", () => ({
    SubredditConfigContext: require("react").createContext(null)
}));
jest.mock("../../util/context/VerifiedAccountsContext", () => ({
    VerifiedAccountsContext: require("react").createContext(null)
}));
jest.mock("../../util/context/MyToastContext", () => ({
    MyToastContext: require("react").createContext(null)
}));
jest.mock("../../util/hooks/useHttp", () => ({
    HttpContext: require("react").createContext(null)
}));
jest.mock("../../util/Util", () => ({TIME_VALUES: []}));
jest.mock("../CollapsableCard", () => ({body}) => <div>{body}</div>);
jest.mock("../Loading", () => () => <div>Loading configs</div>);

function configView(state) {
    return <VerifiedAccountsContext.Provider value={{}}>
        <SubredditConfigContext.Provider value={state}>
            <ExistingConfig subConfigs={[]}/>
        </SubredditConfigContext.Provider>
    </VerifiedAccountsContext.Provider>;
}

test("shows a fetch error instead of claiming there are no configs", () => {
    const state = {isConfigLoaded: true, isConfigLoading: false, configLoadError: false};
    const {rerender} = render(configView(state));
    expect(screen.queryByText("You don't have any configs")).not.toBeNull();
    rerender(configView({...state, configLoadError: true}));
    expect(screen.queryByText("We couldn't load your configs. Please refresh the page to try again.")).not.toBeNull();
    expect(screen.queryByText("You don't have any configs")).toBeNull();
});

test("does not show the empty state while retrying", () => {
    render(configView({isConfigLoaded: true, isConfigLoading: true, configLoadError: false}));
    expect(screen.queryByText("Loading configs")).not.toBeNull();
    expect(screen.queryByText("You don't have any configs")).toBeNull();
});