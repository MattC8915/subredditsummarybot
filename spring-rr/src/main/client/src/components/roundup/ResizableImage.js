import React, {useCallback, useContext, useMemo, useRef, useState} from "react";
import Image from "react-bootstrap/Image";
// import DragResizeContainer from 'react-drag-resize';
// import { Resizable } from 're-resizable';
// import {logger} from "../../util/Util";
// import { useImageSize } from 'react-image-size';
import {GaContext} from "../../App";

export default function ResizableImage(props) {
    // const [dimensions, { loading, error }] = useImageSize('https://example.com/image.jpg');
    let {logger} = useContext(GaContext)

    let [height, setHeight] = useState("auto")
    let [width, setWidth] = useState("75%")
    let [ratio, setRatio] = useState(null)
    let [didInit, setDidInit] = useState(false)
    let imageRef = useRef()

    let url = useMemo(() => {
        let u = props.post.url
        if (props.post.url.includes("reddit.com/media?")) {
            let urlObj = new URL(props.post.url)
            u = urlObj?.searchParams?.get("url")
        }
        return u
    }, [props.post.url])

    let [dragStartX, setDragStartX] = useState(null)
    let [dragStartY, setDragStartY] = useState(null)
    let imageLoad = useCallback(() => {
        if (!didInit && imageRef.current) {
            setDidInit(true)
            setHeight(imageRef.current.offsetHeight)
            setWidth(imageRef.current.offsetWidth)
            let rat = imageRef.current.offsetWidth / imageRef.current.offsetHeight
            setRatio(rat)
            logger("Set width/height", imageRef.current.offsetWidth, imageRef.current.offsetHeight)
            logger("ratio", rat)
        }
    }, [logger, didInit, imageRef])

    let dragImg = useRef();


    let dragStart = useCallback((evnt) => {
        setDragStartX(evnt.screenX)
        setDragStartY(evnt.screenY)
        // evnt.dataTransfer.setDragImage(dragImg.current, 0, 0);
        // evnt.dataTransfer.setDragImage(null, 0, 0);

        // evnt.preventDefault()
        // evnt.stopPropagation()
        // return false
    }, [])

    let dragEnd = useCallback((evnt) => {
        setDragStartX(null)
        setDragStartY(null)
    }, [])

    // TODO drag Y works, drag X does not
    let dragCap = useCallback((evnt) => {
        if (dragStartX == null || dragStartY == null) {
            return false
        }
        let mouseX = evnt.screenX
        let mouseY = evnt.screenY
        if (mouseX === 0 && mouseY === 0) {
            return false
        }
        // logger("dragCap", mouseX, mouseY)
        let xDistance = mouseX - dragStartX
        let absX = Math.abs(xDistance)
        let yDistance = mouseY - dragStartY
        let absY = Math.abs(yDistance)
        let useX = absX > absY
        let isIncrease = useX ? xDistance > 0 : yDistance > 0

        let newWidth, newHeight;
        if (useX) {
            newWidth = isIncrease ? width + absX : width - absX
            newHeight = newWidth / ratio;
            // newHeight = isBigger ? height + absX*ratio : height - absX*ratio
        } else {
            // newWidth = isBigger ? width + absY*ratio : width - absY*ratio
            newHeight = isIncrease ? height + absY : height - absY
            newWidth = newHeight * ratio
        }
        logger("dragStartX", dragStartX, "dragStartY", dragStartY)
        logger("xdistance", xDistance, "yDistance", yDistance, "useX", useX)
        logger("isBigger", isIncrease)
        logger("newWidth", newWidth, "newHeight", newHeight, "newRatio", newWidth / newHeight)
        setWidth(newWidth)
        setHeight(newHeight)
        // evnt.preventDefault()
        // evnt.stopPropagation()
        // return false
    }, [dragStartX, dragStartY, logger, height, ratio, width])

    return (
        <>
            <img alt={"from reddit"}
                style={{display: "none"}}
                ref={dragImg} src="data:null;,"/>

            <a style={{width: "fit-content", display: "block", WebkitUserDrag: "none"}}
               key={url + "_" + props.post.id}
               onDragStart={dragStart} onDragEnd={dragEnd} onDrag={dragCap} target={"_blank"} rel={"noreferrer"}
               href={url}>

           <Image ref={imageRef} className={"expanded_image"}
                  // draggable={false}
                  // style={{WebkitUserDrag: "none"}}
                  // key={url + "_" + props.post.id}
                  // onDragStart={dragStart} onDragEnd={dragEnd} onDrag={dragCap}
               // onDragStart={() => false}
                  onLoad={imageLoad}
                  height={height}
                  width={width}
                  src={url}/>

            </a>
        </>

    )
}