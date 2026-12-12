import React, {useCallback, useContext, useEffect, useMemo, useRef, useState} from "react";

import ReactPlayer from "react-player/lazy";
import useWindowDimensions from "./UseWindowDimensions";

import {R4RSpotifyPlayer} from "../spotify/R4RSpotifyPlayer";
import {embed_sites, ERROR_TOAST} from "../../../util/Util";
import {MediaQueueWrapperContext} from "../state/MediaQueueWrapper";
import EmbeddedRedditPost from "../../roundup/EmbeddedRedditPost";
import {MyToastContext} from "../../../util/context/MyToastContext";
import useDetectMobileScreen from "../../../util/hooks/useDetectMobileScreen";
import {GaContext} from "../../../App";

export function CustomIframe(props) {
    let {logger} = useContext(GaContext)
    let queueContext = useContext(MediaQueueWrapperContext);
    let toastContext = useContext(MyToastContext);
    let media = queueContext.getCurrentItem()
    let iframeRef = useRef();
    let reactPlayerRef = useRef();
    let isPlayingRef = useRef(false);
    let [muted, setMuted] = useState(false);
    let [shouldPlay, setShouldPlay] = useState(false);
    let [soundCloudError, setSoundCloudError] = useState(null);

    const {width} = useWindowDimensions();

    let isPlaylist = useMemo(() => {
        if (!media || !media.mediaType) {
            return false;
        }
        let validMediaTypes = ["playlist", "album", "playlist_or_ep", "music.album", "music.playlist"];
        // logger(`is playlist or album? media type: ${media.mediaType}, answer: ${isTrue}`)
        return validMediaTypes.includes(media.mediaType);
    }, [media]);

    useEffect(() => {
        setMuted(queueContext.data.isMuted)
    }, [queueContext.data.isMuted])

    useEffect(() => {
        setShouldPlay(queueContext.data.shouldBePlaying)
    }, [queueContext.data.shouldBePlaying])


    let currentEmbedSrc = queueContext.getEmbedUrlForCurrentItem()
    let currentItem = queueContext.getCurrentItem()
    let {isMobile} = useDetectMobileScreen();
    let isSoundCloud = currentEmbedSrc?.includes("soundcloud.com") ||
        currentEmbedSrc?.includes("soundcloud.app.goo.gl");

    useEffect(() => {
        setSoundCloudError(null);
    }, [currentEmbedSrc]);

    let playerWidth = useMemo(() => {
        // 275 < x < 1036
        // the min number is arbitrary
        let w = Math.min(width - 20, 1036)
        w = Math.max(w, 275)
        return w;
        // return width
    }, [width])

    let playerHeight = useMemo(() => {
        if (currentEmbedSrc.includes("soundcloud.com")) {
            return 350
        }
        return isMobile ? 300 : 500
    }, [currentEmbedSrc, isMobile])

    let siteSpecificConfig = {
            soundcloud: {
                options: {
                    visual: false,
                    auto_play: true,
                    sharing: true,
                    buying: true,
                    download: true,
                    show_artwork: true,
                    show_user: true
                }
            },
            youtube: {
                playerVars: {
                    autoplay: 1,
                    controls: 1
                }
            },
            vimeo: {
                playerOptions: {
                    autoplay: true,
                    color: "#ADFF2F"
                }
            },
            mixcloud: {
                options: {
                    autoplay: true
                }
            }
        }

    /**
     * Determines if we can use the react-player library for embedding this link
     * All supported media is listed on github. Stay up to date:
     * https://github.com/CookPete/react-player#supported-media
     */
    let canUseReactPlayer = useCallback(() => {
        // let badUrls = []
        let badUrls = ["youtube.com/clip"]
        for (const index in badUrls) {
            let url = badUrls[index]
            if (media?.src?.includes(url)) {
                return false
            }
        }

         //"soundcloud.app.goo.gl", "twitch.tv"
        for (const index in embed_sites.reactplayer) {
            let hostname = embed_sites.reactplayer[index]
            if (media?.src?.includes(hostname)) {
                return true;
            }
        }
        return false;
    }, [media])

    function onPlay() {
        // this is called when the 'play' event is triggered
        queueContext.setPlayingDisplay()
        setShouldPlay(true)
        isPlayingRef.current = true;
    }

    function onPause() {
        queueContext.setPausedDisplay()
        setShouldPlay(false)
        isPlayingRef.current = false;
    }

    function onEnded() {
        logger("media ended");
        isPlayingRef.current = false;
        if (!isPlaylist) {
            logger("Not a playlist, calling on end")
            queueContext.nextQueueItem()
        } else {
            // wait a second, check if another song gets played
            logger("This is a playlist, waiting a second")
            setTimeout(() => {
                if (!isPlayingRef.current) {
                    logger("playlist has ended I think")
                    props.onEnd();
                } else {
                    logger("playlist is still going")
                    // wait another second and check again
                    setTimeout(() => {
                        if (!isPlayingRef.current) {
                            logger("playlist has ended I think")
                            props.onEnd();
                        }
                        logger("playlist is still STILL going")
                    }, 500);
                }
            }, 500);
        }
    }

    function onError(e) {
        logger("onError", e);
        if (isSoundCloud) {
            isPlayingRef.current = false;
            setShouldPlay(false);
            setSoundCloudError("SoundCloud could not play this item in the embedded player.");
            queueContext.setPausedDisplay();
            queueContext.disablePlayButtonToggle(true);
            toastContext.addToast("SoundCloud could not play this item. Try the original link instead.", ERROR_TOAST);
            return;
        }
        toastContext.addToast("Error playing this item", ERROR_TOAST)
    }

    function onReady(e) {
        logger("react player is ready", e.props.url, "shouldBePlaying?", shouldPlay);
    }

    /**
     * Disable the play button. This function is passed down to children
     */
    let callbackDisablePlay = useCallback((shouldDisable) => {
        queueContext.disablePlayButtonToggle(shouldDisable)
    }, [queueContext])

    useEffect(() => {
        if (currentEmbedSrc) {
            if (isSoundCloud && soundCloudError) {
                callbackDisablePlay(true);
                return;
            }
            if (currentEmbedSrc.includes("spotify.com")) {
                return;
            }
            let found = embed_sites.disablePlay.find((url) => {
                return currentEmbedSrc.includes(url) || media?.src?.includes(url)
            })
            if (found) {
                callbackDisablePlay(true)
            } else {
                callbackDisablePlay(false)
            }
        }
    }, [currentEmbedSrc, callbackDisablePlay, media?.src, isSoundCloud, soundCloudError])

    if (currentEmbedSrc?.includes("v.redd.it")) {
        logger("IFRAME - reddit embed for url: " + currentEmbedSrc)
        return (
            <EmbeddedRedditPost useIframe={true} post={currentItem.post}/>
        )
    } else if (isSoundCloud && soundCloudError) {
        return (
            <div className="soundcloud_player_error" role="alert">
                <span>{soundCloudError}</span>{" "}
                <a href={currentEmbedSrc} target="_blank" rel="noreferrer">Open on SoundCloud</a>
            </div>
        )
    } else if (canUseReactPlayer()) {
        logger("IFRAME - React-player for url: " + currentEmbedSrc)
        return (
            <ReactPlayer url={currentEmbedSrc}
                     className={"react-player"}
                     // disableDeferredLoading={true}
                     controls={true}
                     onPlay={onPlay} onPause={onPause} onEnded={onEnded} onError={onError} onReady={onReady}
                     playing={shouldPlay}
                     muted={muted}
                     volume={1}
                     config={siteSpecificConfig}
                     width={playerWidth}
                     height={playerHeight}
                     ref={reactPlayerRef}
                     playsinline={true}
                     pip={true}
                     stopOnUnmount={false}
            />
            // </>
        )
    } else if (currentEmbedSrc.includes("spotify.com")) {
        logger("IFRAME - spotify-player for url: " + currentEmbedSrc)
        return (
            <R4RSpotifyPlayer media={media}
                              onPlay={onPlay} onPause={onPause} onEnded={onEnded} onError={onError}
                              onReady={onReady}
                              playing={shouldPlay}
                              muted={muted}
                              disablePlayCallback={callbackDisablePlay}
                              volume={1}/>
        )
    } else {
        logger("IFRAME - regular old IFRAME for url: " + currentEmbedSrc)
        let className = ""
        let w = "200px"
        let h = "100px"
        let style = {border: "0"};
        if (currentEmbedSrc.includes("music.apple.com")) {
            style={width:"100%", maxWidth:"660px", overflow:"hidden", borderRadius:"10px"}
        }
        if (currentEmbedSrc.includes("bandcamp.com")) {
            if (currentEmbedSrc.includes("/track=")) {
                w = "100%"
                h = "42px"
                className = "iframe_bandcamp_track"
            } else if (currentEmbedSrc.includes("/album=")) {
                w = "350px"
                h = "470px"
                className = "iframe_bandcamp_album"
            }
        }
        return (
            // TODO control iframe https://stackoverflow.com/a/28766463/10901608
            // make it responsive: https://www.w3schools.com/howto/howto_css_responsive_iframes.asp
            <div
                className={"responsive_iframe_container " + className}>
                <iframe title={media && media.title ? media.title : "embedded content"}
                        style={style}
                        className={"responsive_iframe"}
                        id={"media-iframe"}
                        ref={iframeRef}
                        src={currentEmbedSrc}
                        width={w} height={h}
                        allow="accelerometer; autoplay; encrypted-media; gyroscope; picture-in-picture; storage-access"
                        allowFullScreen

                />
                {/*<iframe title="deezer-widget" src="https://widget.deezer.com/widget/auto/track/70018662" width="100%"*/}
                {/*        height="300" frameBorder="0" allowTransparency="true"*/}
                {/*        allow="encrypted-media; clipboard-write"></iframe>*/}
            </div>
        )
    }

}
