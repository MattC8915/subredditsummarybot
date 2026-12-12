import {logger, shortenAccessToken, sss} from "../../../util/Util";
import React, {useCallback, useContext, useEffect, useState} from "react";
import Dropdown from "react-bootstrap/Dropdown";
import Button from "react-bootstrap/Button";
import DropdownButton from 'react-bootstrap/DropdownButton';
import {TbDevices2} from "react-icons/tb";
import {BiRefresh} from "react-icons/bi";
import {VerifiedAccountsContext} from "../../../util/context/VerifiedAccountsContext";
import {SpotifyContext} from "./SpotifyConnect";
import {useAccessToken} from "../../../util/hooks/useAccessToken";

export default function SpotifyDevices() {
    let {spotifyConnect, spotifyState} = useContext(SpotifyContext);

    let [selectedDevice, setSelectedDevice] = useState(null)

    // TODO allDevices can be moved into SpotifyConnectReducer
    let [allDevices, setAllDevices] = useState([])
    let [gotState, setGotState] = useState(false)

    useAccessToken(spotifyConnect.api.getPlaybackState,
        "getPlaybackState", [sss.READY_TO_PLAY_STATUS, sss.SUCCESSFUL_PLAY_STATUS], null,
        spotifyConnect, spotifyState)


    let getDevFunc = useCallback(() => {
        spotifyConnect.api.getDevices()
            .then((resp) => {
                logger("device resp: ", resp?.devices)
                setAllDevices(resp.devices)

                let thisOne = resp.devices.find((d) => {
                    return d.deviceId === spotifyState?.deviceId;
                })
                if (thisOne) {
                    // set selected device to this one. If it isn't actuallly selected spotify will have to tell us in a state_change
                    setSelectedDevice(thisOne);
                }
            }).catch((resp) => {
            logger("error getting devices", resp)
        })
    }, [spotifyConnect.api, spotifyState?.deviceId])

    // now this function will get called every time the spotify access token changes
    let getDevices = useAccessToken(getDevFunc,
        "getDevices", [sss.READY_TO_PLAY_STATUS, sss.SUCCESSFUL_PLAY_STATUS], null,
        spotifyConnect, spotifyState)

    let deviceSelect = useCallback((a, b) => {
        let device = allDevices.find((d) => d.id === a)
        if (device) {
            spotifyConnect.api.setDevice(device)
        }
    }, [allDevices, spotifyConnect.api])

    return <span>
        {allDevices && allDevices.length > 0 && (
            <div style={{display: "inline"}}>
                Devices:
                <DropdownButton id="device-dropdown"
                                title={selectedDevice?.name || <TbDevices2/>}
                                onSelect={deviceSelect}>
                    {allDevices.map((device) => {
                        return <Dropdown.Item eventKey={device.id} key={device.id} >
                            {device.name}
                        </Dropdown.Item>
                    })}
                </DropdownButton>
                <Button onClick={getDevices}>
                    <BiRefresh/>
                </Button>
            </div>
        )}
    </span>
}