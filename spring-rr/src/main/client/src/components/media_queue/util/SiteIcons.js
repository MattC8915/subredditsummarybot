import {FaHome} from "react-icons/fa/index";
import React from "react";
import {site_const} from "./site_const";
import {logger} from "../../../util/Util";

export function isBigIcon(site) {
    return [site_const.discogs, site_const.music_brainz, site_const.tunein,
        site_const.iheartradio, site_const.streamable].includes(site);
}

export function getSiteFromUrl(url) {
    if (!url) {
        return site_const.unknown;
    }
    if (url.startsWith("/r/")) {
        return site_const.reddit
    }
    let hostname = null;
    try {
        let u = new URL(url);
        hostname = u.hostname.replace(/^m\./, "")
            .replace(/^on\./, "")
            .replace(/^www\./, "")
            .replace(/\.com$/, "")
            .replace(/\.tv$/, "")
            .replace(/\.link$/, "")
            .replace(/\.lnk\.to$/, "")
        hostname = hostname.replaceAll(".", "_")
        if (site_const[hostname]) {
            return site_const[hostname]
        } else if (hostname.includes("_bandcamp")) {
            return site_const.bandcamp;
        }
    }catch(err) {
        logger("Error getting site from url: ", url);
    }
    // logger(`unable to get site for url ${url}`)
    return site_const.unknown;
}

export function getSiteIcon(media, smallSize, bigSize) {
    let src = media.src
    if (media.className === "embedly-embed") {
        src = (new URL(src)).searchParams.get("url") || (new URL(src)).searchParams.get("src")
    }
    let site = getSiteFromUrl(src);
    return getImgOrIconForWebsite(site, 25, 50)
}

export function getSiteIconForLink(link) {
    let site = getSiteFromUrl(link)
    return getImgOrIconForWebsite(site, 25, 50)
}


export function getImgOrIconForWebsite(site, smallSize, bigSize) {
    site = site || site_const.unknown;
    let width = smallSize || 35;
    if (isBigIcon(site)) {
        width = bigSize || 70;
    }
    if (site === site_const.official_website) {
        return <FaHome size={"3rem"} role="img" aria-label={getIconAlt(site)}/>;
    }
    // Plain initials are local text, not a brand mark or a remotely hosted logo.
    const initials = site === site_const.unknown ? "?" :
        site.replace(/[^a-z0-9]/gi, "").slice(0, 2).toUpperCase();
    return <span role="img" aria-label={getIconAlt(site)} title={site}
                 style={{display: "inline-flex", alignItems: "center", justifyContent: "center",
                     width, minHeight: 25, fontSize: "0.75rem", fontWeight: "bold",
                     verticalAlign: "middle"}}>
        {initials || "?"}
    </span>;
}

export function getIconAlt(site) {
    return site + " icon";
}
