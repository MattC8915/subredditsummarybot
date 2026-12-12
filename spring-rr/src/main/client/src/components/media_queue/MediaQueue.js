import Button from "react-bootstrap/Button";
import React, {useCallback, useContext, useEffect, useMemo} from "react";
import QueueUpNext from "./QueueUpNext";

import {Container} from "react-bootstrap";
import {CustomIframe} from "./util/CustomIframe";
import {MdQueue} from "react-icons/md";
import Row from "react-bootstrap/Row";
import Col from "react-bootstrap/Col";
import RedditLink from "../roundup/RedditLink";
import ControlButtons from "./ControlButtons";
import {COLLAPSE_ICON, EXPAND_ICON, WARNING_TOAST} from "../../util/Util";
import {MediaQueueWrapperContext} from "./state/MediaQueueWrapper";
import {SpotifyContext} from "./spotify/SpotifyConnect";
import {BiLinkExternal} from "react-icons/bi";

// noinspection ES6UnusedImports
import styles from "../../css/media_queue.scss"
import {MyToastContext} from "../../util/context/MyToastContext";
import useDetectMobileScreen from "../../util/hooks/useDetectMobileScreen";
import {PiPushPinSimpleFill, PiPushPinSimpleSlashFill} from "react-icons/pi";
import {useStateWithLocalStorage} from "../../util/hooks/useSessionStorage";

export default function MediaQueue() {
    let {spotifyConnect} = useContext(SpotifyContext);
    let queueContext = useContext(MediaQueueWrapperContext);
    let queueData = queueContext.data;
    let currentMedia = queueContext.getCurrentItem()
    let currentRedditPost = currentMedia?.post;
    let [isSticky, setIsSticky] = useStateWithLocalStorage("mq-sticky", true)
    // let [isSticky, setIsSticky] = useState(true)

    let {isMobile} = useDetectMobileScreen();


    function onMediaEnd() {
        queueContext.nextQueueItem();
    }
    let toastContext = useContext(MyToastContext);

    useEffect(() => {
        // if the media queue is expanded on mobile: disable scroll on the body
        if (queueData.isQueueExpanded && isMobile && isSticky) {
            // document.querySelector("body").classList.add("no_scroll")
        } else {
            // document.querySelector("body").classList.remove("no_scroll")
        }
    }, [queueData.isQueueExpanded, isMobile, isSticky])

    let controlButtons = (
        <ControlButtons
            isMuted={queueData.isMuted}
            isPlaying={queueData.isPlaying}
            onPlay={() => {
                spotifyConnect.resetFailedPlayCount()
                queueContext.togglePlay()
                // TODO control iframe https://stackoverflow.com/a/28766463/10901608
                if (queueContext.getEmbedUrlForCurrentItem().includes("bandcamp.com")) {
                    toastContext.addToast("This button doesn't work with bandcamp. Use the bandcamp controls.",
                        WARNING_TOAST)
                }
                if (queueContext.getEmbedUrlForCurrentItem().includes("twitch.tv")) {
                    toastContext.addToast("This button doesn't work with twitch. Use the twitch controls.",
                        WARNING_TOAST)
                }
            }}
            onNext={queueContext.nextQueueItem}
            onPrev={queueContext.prevQueueItem}
            onMute={queueContext.toggleMute}
        />
    )
    let getCollapseAndStickyButtons = useCallback(() => {
        return <Col xs={3} md={2} className={"collapse-col"}>
            <Row className={"row-no-margin row-no-wrap"}>
                <Button variant={queueData.isQueueExpanded ? "secondary" : "primary"}
                        onClick={queueContext.toggleShowMediaQueue}>
                    {queueData.isQueueExpanded ? COLLAPSE_ICON : EXPAND_ICON}
                </Button>

                {isMobile && (
                    <Button variant={isSticky ? "secondary" : "primary"}
                            onClick={() => setIsSticky(!isSticky)}>
                        {isSticky ? <PiPushPinSimpleSlashFill/> : <PiPushPinSimpleFill/>}
                    </Button>
                )}
            </Row>
        </Col>
    }, [queueContext.toggleShowMediaQueue, queueData.isQueueExpanded, isMobile, isSticky, setIsSticky])


    return <Container fluid id={"queue_wrapper"}
                      className={isSticky ? "sticky" : ""}>
                      {/*className={"sticky"}>*/}

        {/*Full size version - top row */}
        {queueData.isQueueExpanded && (
            <Row className={"topRowFullSize"} style={{paddingBottom: "1em"}}>
                {/*Collapse button*/}
                {getCollapseAndStickyButtons()}

                {/* Full size: Control buttons*/}
                <Col xs={9} md={5}>
                    {controlButtons}
                </Col>

            </Row>
            )}

        {/*Iframe*/}
        {queueData.queue && queueData.queue.length > 0 ? (
            <Row className={"row-no-margin " + (!queueData.isQueueExpanded ? "hidden" : "")}>
                <Col xs={12} className={"no_padding"} id={"iframe_wrapper"}>
                    <CustomIframe onEnd={onMediaEnd}/>
                </Col>
            </Row>
        ) : queueData.isQueueExpanded && (
            <Row className={"row-no-margin"}>
                <span>The queue is empty, you can add to it by clicking this button &nbsp;</span>
                <Button className={"expand_media_button"} size={"sm"} style={{clear: "both"}}>
                    <MdQueue/>
                </Button>
                <span> &nbsp;beneath links that support it</span>
            </Row>
        )}

        {/*Up next*/}
        {queueData.isQueueExpanded &&
            <>
            <Row xs={12} md={queueData.isQueueExpanded ? 12 : 6} >
                <Col>
                    <RedditLink id={"bottom_reddit_link"}
                                post={currentRedditPost}
                                includeTitle={true}
                    />
                </Col>
            </Row>
            <QueueUpNext/>
            </>
        }

            {/* Minimized media queue*/}
        {!queueData.isQueueExpanded && (
            <>
                <Row id={"sticky_collapse_row"}>
                    {getCollapseAndStickyButtons()}

                    {/*(minified player) play / pause buttons*/}
                    <Col xs={9} md={6}>
                        {controlButtons}
                    </Col>
                    <Col xs={12} sm={11} className={"alignContentCenter"}>
                                    <RedditLink post={currentRedditPost}
                                                includeTitle={true}
                                    />
                                    {/*&nbsp;*/}
                                    {/*&nbsp;*/}
                    </Col>
                    <Col xs={1}>
                        <span style={{textWrap: "nowrap",display: "inline-block"}}>
                            {queueData.playIndex+1} / {queueData.queue.length}

                        </span>
                    </Col>


                </Row>
            </>
            )}

    </Container>

}

