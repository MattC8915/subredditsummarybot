import {useCallback, useRef} from "react";

export default function useScrollToElement(shouldScrollInitially) {
    /**
     * Scrolls to an element the first time it appears on the DOM, so that the element is on the top of the screen
     * NOTE: THIS IS ONLY USED FOR ELEMENTS ON THE EDITCONFIG PAGE RIGHT NOW, THERE is an offset applied that is
     * based on the editconfig banner with save/delete/home buttons
     */
    // let [shouldScroll, setShouldScroll] = useState(shouldScrollInitially);
    const myRef = useRef()

    const scrollToRef = useCallback(() => {
        let bodyOffsetY = document.body.getBoundingClientRect().y
        if (!myRef.current) {
            return;
        }
        let elemOffsetY = myRef.current.getBoundingClientRect().y
        // subtract 75 px because of the header
        let isSmall = window.matchMedia("(max-width: 768px)").matches;
        let additionalOffset = isSmall ? 105 : 76
        let scrollToY = Math.abs(bodyOffsetY) + elemOffsetY - additionalOffset;
        // let scrollToY =  elemOffsetY - additionalOffset;

        // Using set timeout b/c we need to wait for the element to be expanded before we scroll
        setTimeout(() => window.scrollTo(0, scrollToY), 50)
    }, [myRef])


    return {scrollRef: myRef, scrollFunction: scrollToRef};
}