// HostCommand.h
//

#ifndef __HOST_COMMAND_H__
#define __HOST_COMMAND_H__

#include <stdint.h>

#define MAX_BUFFERSIZE      (64)


///////////////////////////////////////////////////////////////////////////
// class HostCommand

class HostCommand
{
public:
    HostCommand();

    enum CommandType {
        CMD_UNKNOWN,
        CMD_MUTE,
        CMD_ALTLOG,
    };

    struct Mute {
        uint8_t state; // 0: unmute, others: mute
    };

    struct AltLog {
        uint8_t  enable;      // 0: stop, 1: start
        uint16_t durationSec; // 0: continuous, >0: auto-stop after N seconds
    };

    struct Command {
        CommandType cmd;
        union {
            Mute   mute;
            AltLog altLog;
        };
    };

public:
    void reset();
    int push(int ch);

    const Command& getLastCommand() {
        return mLastCommand;
    }

protected:
    bool parseBoolean(const char* str);
    
protected:
    char mBuffer[MAX_BUFFERSIZE];
    unsigned int mPos;

    Command mLastCommand;
};

#endif // __HOST_COMMAND_H__
