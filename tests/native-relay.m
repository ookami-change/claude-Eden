// Build as <temporary directory>/bin/mihomo so BridgeAllowed checks our real PID and path.
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>
#include <malloc/malloc.h>
#include <mach/mach.h>

static uint64_t footprint(void) {
    task_vm_info_data_t vm;
    mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    assert(task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &count) == KERN_SUCCESS);
    return vm.phys_footprint;
}

static void measure(int step) {
    malloc_statistics_t stats;
    malloc_zone_statistics(NULL, &stats);
    fprintf(stderr, "%d round trips: %.2f MiB footprint, %u live allocations\n",
            step, footprint() / 1048576.0, stats.blocks_in_use);
}

int main(void) {
    @autoreleasepool {
        alarm(60);
        assert(ClipAllows(@"in",@"in") && !ClipAllows(@"in",@"out"));
        assert(ClipAllows(@"out",@"out") && !ClipAllows(@"out",@"in"));
        assert(!ClipAllows(@"off",@"in") && ClipAllows(@"both",@"out") && ClipAllows(@"both",@"in"));
        for(NSString *secret in @[@"Authorization: Bearer example", @"token=example", @"sk-abcdefghijkl", @"PASSWORD: test"]) {
            NSData *sample=[secret dataUsingEncoding:NSUTF8StringEncoding];
            assert(!ClipSafe(@"text",sample,NO)); // Legacy Guest.
            assert(ClipSafe(@"text",sample,YES));
        }
        NSData *plain=[@"hello" dataUsingEncoding:NSUTF8StringEncoding];
        assert(ClipSafe(@"text",plain,NO) && ClipSafe(@"text",plain,YES));
        assert(!ClipSafe(@"png",plain,NO) && !ClipSafe(@"png",plain,YES));
        signal(SIGPIPE, SIG_IGN);
        char path[PROC_PIDPATHINFO_MAXSIZE];
        assert(proc_pidpath(getpid(), path, sizeof(path)) > 0);
        NSString *base = [[NSString stringWithUTF8String:path] stringByDeletingLastPathComponent];
        assert([base.lastPathComponent isEqual:@"bin"]);
        rootPath = [base.stringByDeletingLastPathComponent stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
        assert([NSFileManager.defaultManager createDirectoryAtPath:rootPath withIntermediateDirectories:YES attributes:nil error:NULL]);
        NSString *lease = [rootPath stringByAppendingPathComponent:@"bridge-lease.json"];
        NSDictionary *valid = @{@"allowed":@YES, @"pid":@(getpid()), @"forwarder_pid":@(getpid()),
            @"valid_until_epoch":@(NSDate.date.timeIntervalSince1970+120),
            @"verification":@{@"country":@"SG", @"http_socks_same_exit":@YES}};
        assert([[NSJSONSerialization dataWithJSONObject:valid options:0 error:NULL] writeToFile:lease atomically:YES]);
        assert(BridgeAllowed());
        NSColor *color;
        NSMutableDictionary *other=[valid mutableCopy];
        other[@"verification"]=@{@"country":@"JP",@"http_socks_same_exit":@YES};
        assert([ExitLabel(@{@"enabled":@YES},other,&color) containsString:@"日本"]);
        assert([ExitLabel(@{@"enabled":@NO},other,&color) containsString:@"暂停"]);
        other[@"valid_until_epoch"]=@0;
        assert([ExitLabel(@{@"enabled":@YES},other,&color) containsString:@"过期"]);
        assert([ExitLabel(@{@"enabled":@YES},@{},&color) containsString:@"未授权"]);

        ConsoleHost *host=[ConsoleHost new];
        host.maintOut=[NSPipe pipe];
        host.maintPending=[NSMutableData data];
        [host.maintOut.fileHandleForWriting writeData:[@"{\"id\":1}\n{\"id\":2}\n" dataUsingEncoding:NSUTF8StringEncoding]];
        NSDictionary *correct=[host maintReadReply:@2 until:[NSDate dateWithTimeIntervalSinceNow:1]];
        assert([correct[@"id"]isEqual:@2]);
        [host.maintOut.fileHandleForWriting writeData:[@"{\"id\":3}\n" dataUsingEncoding:NSUTF8StringEncoding]];
        [host drainMaintStale];
        assert(!host.maintPending.length);
        int client[2], server[2];
        assert(socketpair(AF_UNIX, SOCK_STREAM, 0, client)==0);
        assert(socketpair(AF_UNIX, SOCK_STREAM, 0, server)==0);
        int a=client[1], b=server[1];
        dispatch_group_t group=dispatch_group_create();
        dispatch_group_async(group, dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
            @autoreleasepool { Relay(a,b); close(a); close(b); }
        });
        uint64_t start=0;
        for(int i=1;i<=12000;i++){
            char sent=(char)i, received=0;
            assert(write(client[0],&sent,1)==1 && read(server[0],&received,1)==1 && received==sent);
            assert(write(server[0],&received,1)==1 && read(client[0],&received,1)==1 && received==sent);
            if(i==1000)start=footprint();
            if(i==1000 || i%4000==0)measure(i);
        }
        uint64_t end=footprint();
        assert([@"{}" writeToFile:lease atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
        assert(dispatch_group_wait(group,dispatch_time(DISPATCH_TIME_NOW,3*NSEC_PER_SEC))==0);
        close(client[0]); close(server[0]);
        assert([NSFileManager.defaultManager removeItemAtPath:rootPath error:NULL]);
        if(end > start + 8*1024*1024) return 1;
    }
    return 0;
}
