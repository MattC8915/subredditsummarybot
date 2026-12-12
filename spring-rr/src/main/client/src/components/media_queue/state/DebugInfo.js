import {SpotifyContext} from "../spotify/SpotifyConnect";
import {FaMinusSquare} from "react-icons/fa/index";
import {MediaQueueWrapperContext} from "./MediaQueueWrapper";
import {useCallback, useContext, useMemo, useState} from "react";
import useWindowDimensions from "../util/UseWindowDimensions";
import useDetectMobileScreen from "../../../util/hooks/useDetectMobileScreen";
import Button from "react-bootstrap/Button";
import {useInterval} from "../../../util/hooks/useInterval";

export function DebugInfo() {
    let {spotifyConnect, spotifyState} = useContext(SpotifyContext);
    let ss = spotifyState;
    const {width} = useWindowDimensions();
    let {breakpoint} = useDetectMobileScreen();
    let [collapsed, setCollapsed] = useState(false);
    let queueContext = useContext(MediaQueueWrapperContext);
    let queueData = queueContext.data;

    let buttonClick = useCallback(() => {
        setCollapsed(!collapsed)
    }, [collapsed])

    let [secondsPassed, setSecondsPassed] = useState(0)
    useInterval(() => {
        setSecondsPassed(secondsPassed + 1);
    }, 1000);

    function getTimestampDiff(timestamp) {
        if (!timestamp) {
            return ""
        }
        let difference = Date.now() - timestamp
        let minutesDifference = Math.floor(difference/1000/60);
        difference -= minutesDifference*1000*60
        let secondsDifference = Math.floor(difference/1000);
        return `${minutesDifference} min ${secondsDifference} sec (${timestamp})`
    }

    let apiStateTrimmed = useMemo(() => {
        let state = ss?.apiState
        let last = getTimestampDiff(state?.timestamp)
        return {
            song: state?.item?.name,
            paused: !state?.is_playing,
            progress: state?.progress_ms ? state?.progress_ms / 1000 : 0,
            device_name: state?.device?.name,
            updated: last,
            // track_id: state?.item?.id,
        };
    }, [ss?.apiState])

    let playerStateTrimmed = useMemo(() => {
        let state = ss?.playerState
        let last = getTimestampDiff(state?.timestamp)
        return {
            song: state?.track_window?.current_track?.name,
            paused: state?.paused,
            progress: state?.position ? state?.position / 1000 : 0,
            updated: last,
            // track_id: state?.track_window?.current_track?.id,
        };
    }, [ss?.playerState])

    let queDataTrimmed = useMemo(() => {
        let x = {...queueData};
        x.post = queueContext.getCurrentItem()?.post?.title
        delete x.queue
        delete x.isQueueExpanded
        delete x.playIndex
        delete x.isMuted
        return x;
    }, [queueData, queueContext])

    return <div className={"debug_info white_text"}>
        <Button onClick={buttonClick}><FaMinusSquare/></Button>
            <br/>
            width: {width}
            <br/>
            bp: {breakpoint.label}

        <br/>
        <Button onClick={spotifyConnect.api.getPlaybackState}>Api state</Button>
        <Button onClick={spotifyConnect.updatePlayerState}>Player state</Button>
        <div style={{display: collapsed ? 'none' : 'block'}}>
            <br/>
            <br/>
            <pre>


                <h6>api data</h6>
                {JSON.stringify(apiStateTrimmed, null, 1)}

                <h6>player data</h6>
                {JSON.stringify(playerStateTrimmed, null, 1)}

                {/*<h6>main: {main.stateSource}</h6>*/}

                <h6>queue data</h6>
                {JSON.stringify(queDataTrimmed, null, 1)}

            </pre>

        </div>

    </div>;
}