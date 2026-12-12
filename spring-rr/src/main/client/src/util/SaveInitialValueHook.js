import {useEffect, useRef} from "react";
import {cloneDeep} from "./Util";


/**
 * A hook for saving the initial value of a props argument.
 * It counts the number of component renders, and only sets the initial value on the first render,
 * OR when the forceUpdate() method is called
 * @param initialVal
 * @returns {{current: null, forceUpdate: forceUpdate}}
 */
export function useSaveInitialValue(initialVal) {
    const renderCountRef = useRef(0);
    const value = useRef(null);

    useEffect(() => {
        renderCountRef.current += 1
        if (renderCountRef.current === 1) {
            value.current = cloneDeep(initialVal);
        }
    });

    function forceUpdate(newVal) {
        newVal.isPremade = false;
        value.current = cloneDeep(newVal);
    }

    return {current: value.current, forceUpdate: forceUpdate};
}