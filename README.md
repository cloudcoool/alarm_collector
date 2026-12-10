# alarm_collector
本项目有codex辅助开发，负责连接工厂内机台设备都数据库mysql，进行机台的警报数据采集，并通过nodered，以json格式进行数据上抛，后台通过nodered进行数据的接收
<img width="995" height="720" alt="image" src="https://github.com/user-attachments/assets/f0e91da7-1130-482b-8ef9-9e67e62edece" />
直接选择exe文件即可使用，
新建一个文件夹，里面只需放exe文件即可，方便快捷
若有多个机台需要采集，则分别新建文件夹，每个文件夹以机台编号命名便于区分
如图，左侧进行机台的IP，端口等数据库连接信息的填写，完成编辑后，点击测试连接
<img width="996" height="721" alt="image" src="https://github.com/user-attachments/assets/d84dcb99-c50e-4b70-9fb7-3714169d5723" />
完成连接会跳转到图二，可以读取机台数据库中的表名，若机台表过多，不便读取，也可进行模糊搜索表名，比如输入alarm
获得表名后，在下方栏位，分别填入该表的栏位
<img width="994" height="713" alt="image" src="https://github.com/user-attachments/assets/d8309c51-2aef-43ae-8695-a1c568973f40" />
如图三，右侧为软件组出的json，点击测试发送，即可发送到后台nodered上
cloudcoool，编辑于2026/12/10
