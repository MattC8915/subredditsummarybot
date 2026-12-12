

"""
create table if not exists flask_log(
    id serial primary key,
    timestamp timestamp,
    
    log_level log_level,
    message varchar,
    
    exc_info varchar,
    exc_text varchar,
    filename varchar,
    func_name varchar,
    line_number int,
    level_number int,
    pathname varchar,
    process integer,
    relative_created float,
    stack_info varchar,
    thread integer,
    thread_name varchar
);
"""


