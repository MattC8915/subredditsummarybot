import React from 'react';
import styles from "../../../css/toggle_switch.scss";

function ToggleSwitch(props) {
    return (
        <div className="toggle-switch">
            <input
                type="checkbox"
                className="toggle-switch-checkbox"
                name={props.id}
                checked={props.checked}
                id={props.id}
                onChange={props.onChange}
            />
            <label className="toggle-switch-label" htmlFor={props.id}>
                <span className="toggle-switch-inner"/>
                <span className="toggle-switch-switch"/>
            </label>
        </div>
    );
}

export default ToggleSwitch;