import {VerifiedAccountsContext} from "../context/VerifiedAccountsContext";
import {logger, shortenAccessToken} from "../Util";
import {useContext, useEffect, useState} from "react";

export function useAccessToken(fetchFunc, label, stateWhitelist, stateBlacklist, spotifyConnect, spotifyState) {

    // the access token that this data was fetched with
    let [fetchedWith, setFetchedWith] = useState(null);

    let {spotifyAuth} = useContext(VerifiedAccountsContext);
    let {spotifyAccess} = spotifyAuth

    useEffect(() => {
        let extraCheckValid = true
        if (stateWhitelist) {
            extraCheckValid = spotifyConnect.isState(stateWhitelist)
        }
        if (stateBlacklist) {
            extraCheckValid = extraCheckValid && spotifyConnect.isNotState(stateBlacklist)
        }

        if (spotifyAccess && extraCheckValid && (!fetchedWith || fetchedWith !== spotifyAccess)) {
            logger(`Calling fetch for [${label}] with token [${shortenAccessToken(spotifyAccess)}]. status: [${spotifyState.status.name}]`)
            if (fetchedWith) {
                logger("\t b/c of a new spotify access token")
            }
            setFetchedWith(spotifyAccess)
            fetchFunc()
        }
    }, [fetchFunc, fetchedWith, label, stateBlacklist, spotifyAccess, spotifyConnect, spotifyState?.status?.name, stateWhitelist])

    return fetchFunc;
}
