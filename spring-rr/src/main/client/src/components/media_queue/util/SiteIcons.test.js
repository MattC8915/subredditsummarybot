import {render, screen} from "@testing-library/react";
import {getImgOrIconForWebsite, getSiteIcon, getSiteIconForLink} from "./SiteIcons";
import {site_const} from "./site_const";

// Site recognition is independent of the application's context/provider graph.
jest.mock("../../../util/Util", () => ({logger: jest.fn()}));

test.each([...new Set(Object.values(site_const))])(
    "%s has an accessible local fallback without an image request",
    site => {
        const {container} = render(getImgOrIconForWebsite(site));
        expect(screen.getByRole("img", {name: `${site} icon`})).toBeInTheDocument();
        expect(container.querySelector("img, [src], [href]")).toBeNull();
        if (site !== "site") {
            expect(screen.getByRole("img")).toHaveTextContent(/\S/);
        }
    }
);

test("unknown links use a visible question mark with an accessible label", () => {
    render(getSiteIconForLink("https://example.org/article"));
    expect(screen.getByRole("img", {name: "unknown icon"})).toHaveTextContent("?");
});

test("missing site metadata uses the unknown fallback", () => {
    render(getImgOrIconForWebsite());
    expect(screen.getByRole("img", {name: "unknown icon"})).toHaveTextContent("?");
});

test("embedded media keeps its site label and compact dimensions", () => {
    render(getSiteIcon({
        className: "embedly-embed",
        src: "https://cdn.embedly.com/widgets/media.html?url=https%3A%2F%2Fopen.spotify.com%2Ftrack%2Fexample"
    }));
    expect(screen.getByRole("img", {name: "spotify icon"})).toHaveStyle({width: "25px"});
});
